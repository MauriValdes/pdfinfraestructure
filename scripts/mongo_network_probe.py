"""Read-only MongoDB connectivity probe used by the isolation adapter.

The probe deliberately supports only ping and active-operation census. It
contains no lab database names, test credentials, writes, or offline lifecycle.
Its loopback control channel implements the adapter's existing ``ctl`` probe
contract for established-session checks.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen


_CONNECTIVITY_ERRORS = {
    "AutoReconnect",
    "ConnectionFailure",
    "NetworkTimeout",
    "ServerSelectionTimeoutError",
}
_CONTROL_HOST = "127.0.0.1"
_CONTROL_PORT = 19090


def uri_for_host(uri: str, host: str) -> str:
    """Replace only the URI host, retaining auth, database, and query options."""
    parts = urlsplit(uri)
    if parts.scheme != "mongodb" or not parts.netloc or not host:
        raise ValueError("MongoDB URI or target host is invalid")
    userinfo = f"{parts.netloc.rsplit('@', 1)[0]}@" if "@" in parts.netloc else ""
    address = f"[{host}]" if ":" in host and not host.startswith("[") else host
    port = parts.port or 27017
    return urlunsplit(
        (parts.scheme, f"{userinfo}{address}:{port}", parts.path, parts.query, "")
    )


def _client(uri: str | None = None):
    from pymongo import MongoClient

    selected_uri = uri or os.environ.get("MONGO_URL")
    if not selected_uri:
        raise ValueError("MONGO_URL is required")
    return MongoClient(
        selected_uri,
        serverSelectionTimeoutMS=2500,
        connectTimeoutMS=1500,
        socketTimeoutMS=2500,
        maxPoolSize=1,
        minPoolSize=1,
        retryWrites=False,
    )


def probe(client, operation: str) -> dict:
    """Run a strictly read-only probe and classify network failures precisely."""
    if operation not in {"ping", "census"}:
        return {
            "ok": False,
            "kind": "unexpected_mongo_error",
            "error": "UnsupportedOperation",
        }
    try:
        if operation == "ping":
            result = client.admin.command({"ping": 1})
            if not isinstance(result, dict) or result.get("ok") != 1:
                return {
                    "ok": False,
                    "kind": "unexpected_mongo_error",
                    "error": "InvalidPingResult",
                }
            return {"ok": True, "kind": "connected", "error": None}

        result = client.admin.command({"currentOp": 1, "$all": True})
        if not isinstance(result, dict) or result.get("ok") != 1:
            return {
                "ok": False,
                "kind": "unexpected_mongo_error",
                "error": "InvalidCensusResult",
            }
        clients = sorted(
            {
                entry["client"]
                for entry in result.get("inprog", [])
                if isinstance(entry, dict)
                and entry.get("active") is True
                and isinstance(entry.get("client"), str)
            }
        )
        return {
            "ok": True,
            "kind": "census",
            "scope": "active_operations_only",
            "clients": clients,
        }
    except Exception as error:
        error_name = type(error).__name__
        if error_name in _CONNECTIVITY_ERRORS:
            return {
                "ok": False,
                "kind": "connectivity_denied",
                "error": error_name,
            }
        return {
            "ok": False,
            "kind": "unexpected_mongo_error",
            "error": error_name,
        }


def probe_once(operation: str, host: str | None = None) -> dict:
    uri = os.environ.get(
        "MONGO_INSPECTOR_URL" if operation == "census" else "MONGO_URL"
    )
    if not uri:
        return {
            "ok": False,
            "kind": "unexpected_mongo_error",
            "error": "ConfigurationError",
        }
    try:
        client = _client(uri_for_host(uri, host) if host else uri)
    except Exception as error:
        return {
            "ok": False,
            "kind": "unexpected_mongo_error",
            "error": type(error).__name__,
        }
    try:
        return probe(client, operation)
    finally:
        client.close()


def _serve() -> None:
    client = _client()
    initial = probe(client, "ping")
    if initial.get("ok") is not True:
        client.close()
        raise RuntimeError(f"persistent Mongo probe failed: {initial.get('error')}")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/health":
                self.send_error(404)
                return
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if self.path != "/" or not 0 < length <= 4096:
                    raise ValueError
                request = json.loads(self.rfile.read(length))
                operation = request.get("operation")
                result = (
                    probe_once(operation)
                    if operation == "census"
                    else probe(client, operation)
                )
                body = json.dumps(result, separators=(",", ":")).encode()
            except Exception:
                body = b'{"ok":false,"kind":"unexpected_mongo_error","error":"InvalidProbeRequest"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:
            return

    server = ThreadingHTTPServer((_CONTROL_HOST, _CONTROL_PORT), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        client.close()


def _wait_ready(timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urlopen(f"http://{_CONTROL_HOST}:{_CONTROL_PORT}/health", timeout=0.5) as response:
                if response.status == 200:
                    return
        except (OSError, URLError):
            time.sleep(0.1)
    raise RuntimeError("persistent Mongo probe did not become ready")


def _control(operation: str, label: str) -> dict:
    payload = json.dumps({"operation": operation, "label": label}).encode()
    request = Request(
        f"http://{_CONTROL_HOST}:{_CONTROL_PORT}/",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=8) as response:
        result = json.loads(response.read())
    if not isinstance(result, dict):
        raise RuntimeError("persistent Mongo probe returned invalid JSON")
    return result


def _supervise(command: list[str]) -> int:
    if not command:
        raise ValueError("supervised application command is missing")
    probe_process = subprocess.Popen(
        [sys.executable, __file__, "serve"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    application = None
    received_signal: int | None = None
    previous_handlers = {}

    def stop(signum, _frame) -> None:
        nonlocal received_signal
        received_signal = signum
        if application is not None and application.poll() is None:
            application.terminate()

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, stop)
        _wait_ready()
        if received_signal is not None:
            return 128 + received_signal
        application_environment = os.environ.copy()
        application_environment.pop("MONGO_INSPECTOR_URL", None)
        application = subprocess.Popen(command, env=application_environment)
        while True:
            try:
                result = application.wait()
                break
            except InterruptedError:
                continue
        return 128 + received_signal if received_signal is not None else result
    finally:
        if application is not None and application.poll() is None:
            application.terminate()
            try:
                application.wait(timeout=5)
            except subprocess.TimeoutExpired:
                application.kill()
                application.wait()
        if probe_process.poll() is None:
            probe_process.terminate()
            try:
                probe_process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                probe_process.kill()
                probe_process.wait()
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        raise SystemExit("probe mode is required")
    mode, *remaining = args
    if mode == "once":
        if not remaining:
            raise SystemExit("probe operation is required")
        operation, *args = remaining
        # Adapter contract: once <operation> <unique-label> [direct-host].
        # Labels provide auditable invocation identity, but are not echoed.
        if len(args) not in {1, 2} or not args[0]:
            raise SystemExit("once requires a unique label and optional direct host")
        print(json.dumps(probe_once(operation, args[1] if len(args) == 2 else None)))
        return 0
    if mode == "ctl":
        if len(remaining) != 2:
            raise SystemExit("ctl requires operation and label")
        print(json.dumps(_control(remaining[0], remaining[1])))
        return 0
    if mode == "serve":
        _serve()
        return 0
    if mode == "wait":
        _wait_ready()
        return 0
    if mode == "supervise":
        return _supervise(remaining)
    if mode == "census":
        print(json.dumps(probe_once("census")))
        return 0
    raise SystemExit("unknown probe mode")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"MongoDB probe failed: {type(error).__name__}", file=sys.stderr)
        raise SystemExit(1) from None
