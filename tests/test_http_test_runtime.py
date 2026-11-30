"""Pruebas locales del cliente real y del alcance de limpieza HTTP TEST."""

from pathlib import Path
import subprocess

import httpx
import pytest

from tests.http_test_config import HttpTestConfig
from tests.http_test_runtime import (
    MongoTestOperationError,
    MongoTestStore,
    OwnedUploadScope,
    create_real_http_client,
    run_mongo_test_action,
)
from tests.integration_support import make_valid_pdf, UploadPayload
from tests.runtime_validation import RuntimeValidationError


pytestmark = [pytest.mark.local, pytest.mark.security]


def _config():
    return HttpTestConfig(
        base_url="http://127.0.0.1:18080",
        compose_project="pdf-http-test",
        database="pdf_database_test",
        compose_file=Path("docker-compose.http-test.yml"),
    )


def _patch_loader(monkeypatch, config):
    monkeypatch.setattr(
        "tests.http_test_runtime.load_http_test_config",
        lambda: config,
    )


def test_real_client_requires_authorization_before_validation_or_creation(
    monkeypatch,
):
    monkeypatch.delenv("PDF_HTTP_TESTS", raising=False)
    calls = []
    monkeypatch.setattr(
        "tests.http_test_runtime.load_http_test_config",
        lambda: calls.append("config"),
    )
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: calls.append("client"),
    )

    with pytest.raises(RuntimeValidationError, match="PDF_HTTP_TESTS=1"):
        create_real_http_client(_config(), runtime_validator=lambda _: calls.append("runtime"))

    assert calls == []


def test_real_client_validates_runtime_before_construction_and_is_pinned(
    monkeypatch,
):
    monkeypatch.setenv("PDF_HTTP_TESTS", "1")
    config = _config()
    _patch_loader(monkeypatch, config)
    order = []
    client_marker = object()
    captured = {}
    transport_marker = object()
    transport_calls = []

    def validate(received):
        assert received == config
        order.append("runtime")
        return object()

    def construct(**kwargs):
        order.append("client")
        captured.update(kwargs)
        return client_marker

    def make_transport(**kwargs):
        transport_calls.append(kwargs)
        return transport_marker

    monkeypatch.setattr(httpx, "Client", construct)
    monkeypatch.setattr(httpx, "HTTPTransport", make_transport)

    result = create_real_http_client(config, runtime_validator=validate)

    assert result is client_marker
    assert order == ["runtime", "client"]
    assert captured["base_url"] == "http://127.0.0.1:18080"
    assert captured["trust_env"] is False
    assert captured["follow_redirects"] is False
    assert isinstance(captured["timeout"], httpx.Timeout)
    assert captured["transport"] is transport_marker
    assert transport_calls == [{"retries": 0}]


def test_real_client_does_not_construct_if_runtime_identity_fails(monkeypatch):
    monkeypatch.setenv("PDF_HTTP_TESTS", "1")
    config = _config()
    _patch_loader(monkeypatch, config)
    constructed = []
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: constructed.append(kwargs))

    def fail(_):
        raise RuntimeError("identity mismatch")

    with pytest.raises(RuntimeError, match="identity mismatch"):
        create_real_http_client(config, runtime_validator=fail)

    assert constructed == []


def test_real_client_rejects_config_override(monkeypatch):
    monkeypatch.setenv("PDF_HTTP_TESTS", "1")
    approved = _config()
    _patch_loader(monkeypatch, approved)
    unsafe = HttpTestConfig(
        base_url="http://127.0.0.1:8080",
        compose_project="pdf-http-test",
        database="pdf_database_test",
        compose_file=approved.compose_file,
    )

    with pytest.raises(RuntimeValidationError, match="configuración TEST aprobada"):
        create_real_http_client(unsafe, runtime_validator=lambda _: None)


def test_cleanup_payload_contains_only_accepted_ids_and_registered_checksums():
    class FakeStore:
        def __init__(self):
            self.cleanup_args = None

        def inspect(self, checksums):
            return {"documents": [], "files": []}

        def cleanup(self, checksums, owned):
            self.cleanup_args = (checksums, owned)
            return {"ok": True, "pending": []}

    store = FakeStore()
    scope = OwnedUploadScope(store)  # type: ignore[arg-type]
    payload_a = UploadPayload(make_valid_pdf("owned-a"), "owned-a.pdf", "application/pdf")
    payload_b = UploadPayload(make_valid_pdf("uncertain-b"), "uncertain-b.pdf", "application/pdf")
    checksum_a = scope.prepare("owned-a", payload_a)
    checksum_b = scope.prepare("uncertain-b", payload_b)
    scope.record_accepted(checksum_a, 202, "0123456789abcdef01234567")
    scope.record_accepted(checksum_b, 200, "89abcdef0123456789abcdef")

    result = scope.cleanup()

    checksums, owned = store.cleanup_args
    assert set(checksums) == {checksum_a, checksum_b}
    assert owned == [
        {
            "checksum": checksum_a,
            "document_id": "0123456789abcdef01234567",
            "filename": "owned-a.pdf",
        }
    ]
    assert result["pending"] == []


def test_mongo_action_uses_sudo_noninteractive_and_never_passes_uri(
    monkeypatch,
):
    monkeypatch.setenv("HTTP_TEST_DOCKER_MODE", "sudo")
    secret = "mongodb://pdf_ms3_test:never-display@db/pdf_database_test"
    captured = {}

    def fake_run(arguments, **kwargs):
        captured["arguments"] = arguments
        captured.update(kwargs)
        return subprocess.CompletedProcess(
            arguments, 0, stdout='{"ok":true}', stderr=secret
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = run_mongo_test_action(
        "a" * 64,
        "172.31.0.2",
        "inspect",
        {"checksums": []},
    )

    assert result == {"ok": True}
    assert captured["arguments"][:4] == ["sudo", "-n", "docker", "exec"]
    assert captured["arguments"][4:6] == ["a" * 64, "uv"]
    assert secret not in captured["arguments"]
    assert captured["shell"] is False
    assert captured["timeout"] > 0


def test_mongo_action_rejects_invalid_targets_before_subprocess(monkeypatch):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("subprocess must not run"),
    )

    with pytest.raises(MongoTestOperationError):
        run_mongo_test_action("crud-service", "172.31.0.2", "cleanup", {})
    with pytest.raises(MongoTestOperationError):
        run_mongo_test_action("a" * 64, "172.31.0.2", "delete_all", {})
