"""RED contract for the production Compose probe, independent of lab fixtures."""

import importlib.util
from pathlib import Path

import pytest


PROBE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "mongo_network_probe.py"


def _probe_module():
    spec = importlib.util.spec_from_file_location("mongo_network_probe", PROBE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_direct_probe_uri_preserves_credentials_and_options_but_pins_ip():
    probe = _probe_module()

    assert probe.uri_for_host(
        "mongodb://app:p%40ss@db:27017/pdf_database_dev?authSource=pdf_database_dev",
        "172.29.3.10",
    ) == (
        "mongodb://app:p%40ss@172.29.3.10:27017/pdf_database_dev"
        "?authSource=pdf_database_dev"
    )


def test_probe_reports_only_positive_connection_or_recognized_connectivity_denial():
    probe = _probe_module()

    class Client:
        def __init__(self, error=None):
            self.error = error
            self.admin = self

        def command(self, _command):
            if self.error:
                raise self.error
            return {"ok": 1}

    assert probe.probe(Client(), "ping") == {
        "ok": True,
        "kind": "connected",
        "error": None,
    }
    denied = probe.probe(Client(type("AutoReconnect", (Exception,), {})()), "ping")
    assert denied == {
        "ok": False,
        "kind": "connectivity_denied",
        "error": "AutoReconnect",
    }


def test_probe_does_not_misclassify_authentication_as_network_denial_or_leak_error():
    probe = _probe_module()
    error = type("OperationFailure", (Exception,), {})(
        "mongodb://app:super-secret@db/pdf_database_dev"
    )
    result = probe.probe(type("Client", (), {"admin": type("Admin", (), {
        "command": lambda _self, _command: (_ for _ in ()).throw(error)
    })()})(), "ping")

    assert result["ok"] is False
    assert result["kind"] == "unexpected_mongo_error"
    assert result["error"] == "OperationFailure"
    assert "super-secret" not in repr(result)


def test_probe_rejects_unapproved_operations_without_mongo_mutations():
    probe = _probe_module()

    result = probe.probe(object(), "write")

    assert result == {
        "ok": False,
        "kind": "unexpected_mongo_error",
        "error": "UnsupportedOperation",
    }


def test_census_uses_exclusive_inspector_credential_not_application_uri(monkeypatch):
    probe = _probe_module()
    selected = []

    class Client:
        def __init__(self, uri):
            selected.append(uri)
            self.admin = self

        def command(self, command):
            assert command == {"currentOp": 1, "$all": True}
            return {"ok": 1, "inprog": []}

        def close(self):
            pass

    monkeypatch.setenv("MONGO_URL", "mongodb://app:app-secret@db:27017/app")
    monkeypatch.setenv(
        "MONGO_INSPECTOR_URL",
        "mongodb://inspector:inspector-secret@db:27017/admin?authSource=admin",
    )
    monkeypatch.setattr(probe, "_client", lambda uri=None: Client(uri))

    result = probe.probe_once("census")

    assert result["ok"] is True
    assert selected == [
        "mongodb://inspector:inspector-secret@db:27017/admin?authSource=admin"
    ]


def test_application_child_does_not_receive_inspector_credential(monkeypatch):
    probe = _probe_module()
    captured = {}

    class Process:
        def __init__(self, command, **kwargs):
            captured[tuple(command)] = kwargs
            self.pid = len(captured)

        def poll(self):
            return 0

        def terminate(self):
            pass

        def wait(self, **_kwargs):
            return 0

    monkeypatch.setenv("MONGO_INSPECTOR_URL", "mongodb://inspector:secret@db/admin")
    monkeypatch.setattr(probe.subprocess, "Popen", Process)
    monkeypatch.setattr(probe, "_wait_ready", lambda: None)

    result = probe._supervise(["application"])

    assert result == 0
    application = captured[("application",)]
    assert "MONGO_INSPECTOR_URL" not in application["env"]
