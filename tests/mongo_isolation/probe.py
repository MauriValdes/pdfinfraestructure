"""Persistent MongoDB connectivity and write probe used by the isolation lab."""

import ipaddress
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

from pymongo import MongoClient, errors

client = MongoClient(
    os.environ["MONGO_URI"],
    serverSelectionTimeoutMS=2500,
    connectTimeoutMS=1500,
    socketTimeoutMS=2500,
    maxPoolSize=1,
    minPoolSize=1,
    retryWrites=False,
)


def uri_for_host(host: str) -> str:
    parsed = urlsplit(os.environ["MONGO_URI"])
    address = f"[{host}]" if ipaddress.ip_address(host).version == 6 else host
    userinfo = parsed.netloc.rsplit("@", 1)[0] + "@"
    netloc = f"{userinfo}{address}:{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))


def attempt(operation: str, label: str, host: str | None = None) -> dict:
    probe_client = client if host is None else MongoClient(
        uri_for_host(host),
        serverSelectionTimeoutMS=2500,
        connectTimeoutMS=1500,
        socketTimeoutMS=2500,
        maxPoolSize=1,
        retryWrites=False,
    )
    probe_database = probe_client["isolation_lab"]
    try:
        if operation == "write":
            result = probe_database.probe_writes.insert_one({"label": label})
            return {"ok": True, "kind": "written", "inserted_id": str(result.inserted_id)}
        if operation == "ping":
            probe_client.admin.command("ping")
            return {"ok": True, "kind": "connected"}
        if operation == "census":
            current = probe_client.admin.command({"currentOp": 1, "$all": True})
            clients = sorted({
                entry["client"]
                for entry in current.get("inprog", [])
                if entry.get("active") is True
                if isinstance(entry.get("client"), str)
            })
            return {
                "ok": True,
                "kind": "census",
                "scope": "active_operations_only",
                "clients": clients,
            }
        if operation == "verify-present":
            count = probe_database.probe_writes.count_documents({"label": label})
            return {
                "ok": count == 1,
                "kind": "verified" if count == 1 else "missing",
                "count": count,
            }
        if operation == "verify-absent":
            count = probe_database.probe_writes.count_documents({"label": label})
            return {
                "ok": count == 0,
                "kind": "verified" if count == 0 else "persisted",
                "count": count,
            }
        raise ValueError("unsupported probe operation")
    except (
        errors.AutoReconnect,
        errors.ConnectionFailure,
        errors.NetworkTimeout,
        errors.ServerSelectionTimeoutError,
    ) as error:
        if isinstance(error, errors.ServerSelectionTimeoutError):
            classification = "ServerSelectionTimeoutError"
        elif isinstance(error, errors.NetworkTimeout):
            classification = "NetworkTimeout"
        else:
            # Normalize PyMongo internals such as _OperationCancelled to the
            # stable public connectivity category used by the adapter.
            classification = "ConnectionFailure"
        return {"ok": False, "kind": "connectivity_denied", "error": classification}
    except errors.PyMongoError as error:
        detail = str(error).replace(os.environ["MONGO_URI"], "[URI REDACTED]")[:240]
        return {
            "ok": False,
            "kind": "unexpected_mongo_error",
            "error": type(error).__name__,
            "detail": detail,
        }
    finally:
        if host is not None:
            probe_client.close()


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "serve":
        try:
            client.admin.command("ping")
        except Exception as error:
            raise SystemExit(f"MongoDB probe initialization failed: {type(error).__name__}")

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                result = attempt(request["operation"], request.get("label", "probe"))
                body = json.dumps(result).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        ThreadingHTTPServer(("127.0.0.1", 19090), Handler).serve_forever()
    elif mode == "once":
        print(json.dumps(attempt(
            sys.argv[2],
            sys.argv[3] if len(sys.argv) > 3 else "one-shot",
            sys.argv[4] if len(sys.argv) > 4 else None,
        )))
    elif mode == "verify":
        print(json.dumps(attempt(sys.argv[2], sys.argv[3])))
    elif mode == "ctl":
        payload = json.dumps({"operation": sys.argv[2], "label": sys.argv[3]}).encode()
        request = Request("http://127.0.0.1:19090/", data=payload, method="POST")
        with urlopen(request, timeout=8) as response:
            print(response.read().decode())
    elif mode == "denied":
        result = attempt("write", "external-client")
        print(json.dumps(result))
        sys.exit(0 if not result["ok"] else 1)
    else:
        raise SystemExit("unknown probe mode")
