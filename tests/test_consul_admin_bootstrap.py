"""Unit contracts for safe initialization of Consul's bootstrap credential."""

import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

import certifi
import httpx
import pytest


CONSUL_URL = "https://consul.test:8501"
ADMIN_POLICY = "global-management"


def _bootstrap_api():
    try:
        module = importlib.import_module("scripts.consul_admin_bootstrap")
    except ModuleNotFoundError as exc:
        if exc.name in {"scripts", "scripts.consul_admin_bootstrap"}:
            pytest.fail(
                "Missing scripts.consul_admin_bootstrap.ConsulACLBootstrapper"
            )
        raise

    try:
        return (
            module.ConsulACLBootstrapper,
            module.ConsulAdminCredential,
            module.ConsulBootstrapError,
        )
    except AttributeError as exc:
        pytest.fail(f"Consul bootstrap public contract is incomplete: {exc}")


def _admin_response(secret_id: str) -> dict:
    return {
        "AccessorID": "test-accessor-id",
        "SecretID": secret_id,
        "Policies": [{"Name": ADMIN_POLICY, "ID": "test-policy-id"}],
    }


def _make_bootstrapper(
    monkeypatch,
    credential_file: Path,
    transport: httpx.BaseTransport,
    *,
    consul_url: str = CONSUL_URL,
    ca_file: str = certifi.where(),
    timeout: float = 4.0,
):
    bootstrapper_class, credential_class, error_class = _bootstrap_api()
    return (
        bootstrapper_class(
            consul_url=consul_url,
            ca_file=ca_file,
            credential_file=credential_file,
            timeout=timeout,
            transport=transport,
        ),
        credential_class,
        error_class,
    )


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_bootstrap_transport_requires_https_and_positive_finite_timeout(
    tmp_path: Path, monkeypatch, timeout: float
):
    credential_file = tmp_path / "admin.secret"
    transport = httpx.MockTransport(lambda request: httpx.Response(200))

    with pytest.raises((ValueError, _bootstrap_api()[2])):
        _make_bootstrapper(
            monkeypatch,
            credential_file,
            transport,
            timeout=timeout,
        )


def test_bootstrap_rejects_http_endpoint(tmp_path: Path, monkeypatch):
    transport = httpx.MockTransport(lambda request: httpx.Response(200))

    with pytest.raises((ValueError, _bootstrap_api()[2])):
        _make_bootstrapper(
            monkeypatch,
            tmp_path / "admin.secret",
            transport,
            consul_url="http://consul.test:8500",
        )


def test_bootstrap_uses_https_configured_ca_and_explicit_timeout(
    tmp_path: Path, monkeypatch
):
    options = []
    real_client = httpx.Client

    def record_client_options(**kwargs):
        options.append(kwargs.copy())
        return real_client(**kwargs)

    monkeypatch.setattr(httpx, "Client", record_client_options)
    ca_file = certifi.where()
    transport = httpx.MockTransport(lambda request: httpx.Response(403))
    bootstrapper, _, error_class = _make_bootstrapper(
        monkeypatch,
        tmp_path / "admin.secret",
        transport,
        ca_file=ca_file,
        timeout=6.5,
    )
    try:
        with pytest.raises(error_class):
            bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert len(options) == 1
    assert str(options[0]["base_url"]) == CONSUL_URL
    assert options[0]["verify"] == ca_file
    assert options[0]["timeout"] == 6.5


def test_redirect_during_token_validation_is_not_followed(tmp_path: Path, monkeypatch):
    credential_file = tmp_path / "consul-admin.secret"
    credential_file.write_text("local-admin-secret\n", encoding="utf-8")
    requests = []

    def redirect(request):
        requests.append(request)
        return httpx.Response(
            302,
            headers={"Location": "https://attacker.invalid/collect"},
        )

    bootstrapper, _, error_class = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(redirect),
    )
    try:
        with pytest.raises(error_class):
            bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert len(requests) == 1
    assert requests[0].url.host == "consul.test"
    assert requests[0].headers["X-Consul-Token"] == "local-admin-secret"


@pytest.mark.skipif(os.name != "posix", reason="POSIX credential permissions")
def test_bootstrap_secret_is_persisted_restrictively_before_http_request(
    tmp_path: Path, monkeypatch
):
    credential_file = tmp_path / "private" / "consul-admin.secret"
    requests = []

    def bootstrap(request):
        requests.append(request)
        body = json.loads(request.content)
        secret_id = body["BootstrapSecret"]
        assert credential_file.is_file()
        assert credential_file.read_text(encoding="utf-8").strip() == secret_id
        assert credential_file.stat().st_mode & 0o777 == 0o600
        return httpx.Response(200, json=_admin_response(secret_id))

    bootstrapper, credential_class, _ = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(bootstrap),
    )
    try:
        credential = bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert isinstance(credential, credential_class)
    assert len(requests) == 1
    assert requests[0].method == "PUT"
    assert requests[0].url.path == "/v1/acl/bootstrap"
    assert requests[0].url.scheme == "https"
    assert credential.secret_id == credential_file.read_text(encoding="utf-8").strip()


def test_bootstrap_secret_is_a_canonical_uuid(tmp_path: Path, monkeypatch):
    credential_file = tmp_path / "consul-admin.secret"
    requests = []

    def successful_bootstrap(request):
        requests.append(request)
        secret_id = json.loads(request.content)["BootstrapSecret"]
        try:
            parsed_secret_id = uuid.UUID(secret_id)
        except (ValueError, TypeError, AttributeError):
            pytest.fail("BootstrapSecret must be a canonical UUID")
        assert str(parsed_secret_id) == secret_id
        return httpx.Response(200, json=_admin_response(secret_id))

    bootstrapper, _, _ = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(successful_bootstrap),
    )
    try:
        bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert len(requests) == 1


def test_persistence_failure_cleans_staged_file_and_never_requests_bootstrap(
    tmp_path: Path, monkeypatch
):
    credential_file = tmp_path / "private" / "consul-admin.secret"
    requests = []
    bootstrapper, _, error_class = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(
            lambda request: requests.append(request) or httpx.Response(200)
        ),
    )

    def fail_fsync(_descriptor):
        raise OSError("simulated storage failure")

    monkeypatch.setattr(os, "fsync", fail_fsync)
    try:
        with pytest.raises(error_class):
            bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert not credential_file.exists()
    assert list(credential_file.parent.iterdir()) == []
    assert requests == []


def test_close_releases_injected_http_transport(tmp_path: Path, monkeypatch):
    class TrackingTransport(httpx.MockTransport):
        closed = False

        def close(self):
            self.closed = True
            super().close()

    transport = TrackingTransport(lambda request: httpx.Response(403))
    bootstrapper, _, _ = _make_bootstrapper(
        monkeypatch,
        tmp_path / "admin.secret",
        transport,
    )

    bootstrapper.close()
    bootstrapper.close()

    assert transport.closed


def test_existing_admin_credential_is_validated_and_reused_without_rebootstrap(
    tmp_path: Path, monkeypatch
):
    credential_file = tmp_path / "consul-admin.secret"
    existing_secret = "existing-admin-secret-id"
    credential_file.write_text(existing_secret + "\n", encoding="utf-8")
    requests = []

    def validate_existing(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.url.path == "/v1/acl/token/self"
        assert request.headers["X-Consul-Token"] == existing_secret
        return httpx.Response(200, json=_admin_response(existing_secret))

    bootstrapper, credential_class, _ = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(validate_existing),
    )
    try:
        first = bootstrapper.ensure_bootstrapped()
        second = bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert isinstance(first, credential_class)
    assert first.secret_id == second.secret_id == existing_secret
    assert all(request.url.path != "/v1/acl/bootstrap" for request in requests)
    assert credential_file.read_text(encoding="utf-8").strip() == existing_secret


def test_lost_bootstrap_response_recovers_using_pre_saved_credential(
    tmp_path: Path, monkeypatch, caplog
):
    credential_file = tmp_path / "consul-admin.secret"
    accepted_secret = None
    requests = []

    def lose_bootstrap_response(request):
        nonlocal accepted_secret
        requests.append(request)
        if request.url.path == "/v1/acl/bootstrap":
            accepted_secret = json.loads(request.content)["BootstrapSecret"]
            assert credential_file.read_text(encoding="utf-8").strip() == accepted_secret
            raise httpx.ReadTimeout("response interrupted", request=request)

        assert request.url.path == "/v1/acl/token/self"
        assert request.headers["X-Consul-Token"] == accepted_secret
        return httpx.Response(200, json=_admin_response(accepted_secret))

    bootstrapper, credential_class, _ = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(lose_bootstrap_response),
    )
    try:
        credential = bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert isinstance(credential, credential_class)
    assert credential.secret_id == accepted_secret
    assert sum(request.url.path == "/v1/acl/bootstrap" for request in requests) == 1
    assert all(accepted_secret not in str(request.url) for request in requests)
    assert accepted_secret not in repr(credential)
    assert accepted_secret not in caplog.text


def test_failed_bootstrap_does_not_expose_persisted_secret_in_exception_or_logs(
    tmp_path: Path, monkeypatch, caplog
):
    credential_file = tmp_path / "consul-admin.secret"
    generated_secret = None

    def fail_after_request(request):
        nonlocal generated_secret
        if request.url.path == "/v1/acl/bootstrap":
            generated_secret = json.loads(request.content)["BootstrapSecret"]
            assert credential_file.read_text(encoding="utf-8").strip() == generated_secret
            raise httpx.ConnectError(
                f"connection failed while using {generated_secret}",
                request=request,
            )
        return httpx.Response(403)

    bootstrapper, _, error_class = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(fail_after_request),
    )
    try:
        with pytest.raises(error_class) as error:
            bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert generated_secret is not None
    assert credential_file.read_text(encoding="utf-8").strip() == generated_secret
    assert generated_secret not in str(error.value)
    assert generated_secret not in repr(error.value)
    assert generated_secret not in caplog.text


@pytest.mark.parametrize(
    "transport_error",
    [
        httpx.ConnectError,
        httpx.WriteError,
        httpx.ReadError,
        httpx.RemoteProtocolError,
    ],
)
def test_ambiguous_transport_failure_recovers_if_consul_accepted_candidate(
    tmp_path: Path, monkeypatch, transport_error
):
    credential_file = tmp_path / "consul-admin.secret"
    accepted_secret = None
    requests = []

    def transport_handler(request):
        nonlocal accepted_secret
        requests.append(request)
        if request.url.path == "/v1/acl/bootstrap":
            accepted_secret = json.loads(request.content)["BootstrapSecret"]
            assert credential_file.read_text(encoding="utf-8").strip() == accepted_secret
            raise transport_error("response lost", request=request)
        assert request.url.path == "/v1/acl/token/self"
        assert request.headers["X-Consul-Token"] == accepted_secret
        return httpx.Response(200, json=_admin_response(accepted_secret))

    bootstrapper, credential_class, _ = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(transport_handler),
    )
    try:
        credential = bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert isinstance(credential, credential_class)
    assert credential.secret_id == accepted_secret
    assert sum(request.url.path == "/v1/acl/bootstrap" for request in requests) == 1


def test_bootstrapped_server_without_valid_local_credential_fails_closed(
    tmp_path: Path, monkeypatch, caplog
):
    credential_file = tmp_path / "consul-admin.secret"
    requests = []

    def already_bootstrapped(request):
        requests.append(request)
        return httpx.Response(
            403,
            json={"message": "ACL bootstrap already completed"},
        )

    bootstrapper, _, error_class = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(already_bootstrapped),
    )
    try:
        with pytest.raises(error_class) as error:
            bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert len(requests) == 1
    assert requests[0].url.path == "/v1/acl/bootstrap"
    assert not credential_file.exists()
    assert "operator" in str(error.value).lower()
    assert "reset" not in str(error.value).lower()
    assert not re.search(r"[?&](?:token|secret|credential)=", str(requests[0].url), re.I)
    assert "BootstrapSecret" not in caplog.text


def test_invalid_existing_credential_is_preserved_and_never_rebootstrapped(
    tmp_path: Path, monkeypatch, caplog
):
    credential_file = tmp_path / "consul-admin.secret"
    invalid_secret = "invalid-admin-secret-id"
    credential_file.write_text(invalid_secret + "\n", encoding="utf-8")
    requests = []

    def reject_existing(request):
        requests.append(request)
        return httpx.Response(
            403,
            json={"message": f"invalid credential {invalid_secret}"},
        )

    bootstrapper, _, error_class = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(reject_existing),
    )
    try:
        with pytest.raises(error_class) as error:
            bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert len(requests) == 1
    assert requests[0].url.path == "/v1/acl/token/self"
    assert credential_file.read_text(encoding="utf-8").strip() == invalid_secret
    assert invalid_secret not in str(error.value)
    assert invalid_secret not in repr(bootstrapper)
    assert invalid_secret not in caplog.text
    assert all(invalid_secret not in str(request.url) for request in requests)


def test_existing_non_admin_token_is_not_accepted_or_replaced(
    tmp_path: Path, monkeypatch
):
    credential_file = tmp_path / "consul-admin.secret"
    runtime_secret = "valid-but-not-administrative"
    credential_file.write_text(runtime_secret + "\n", encoding="utf-8")
    requests = []

    def identify_runtime_token(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "AccessorID": "runtime-accessor",
                "SecretID": runtime_secret,
                "Policies": [{"Name": "ms2-registration", "ID": "runtime-policy"}],
            },
        )

    bootstrapper, _, error_class = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(identify_runtime_token),
    )
    try:
        with pytest.raises(error_class):
            bootstrapper.ensure_bootstrapped()
    finally:
        bootstrapper.close()

    assert len(requests) == 1
    assert requests[0].url.path == "/v1/acl/token/self"
    assert credential_file.read_text(encoding="utf-8").strip() == runtime_secret


def test_admin_credential_is_never_sent_in_a_url_or_process_arguments(
    tmp_path: Path, monkeypatch
):
    credential_file = tmp_path / "consul-admin.secret"
    seen_requests = []
    process_args = []
    def reject_process(*args, **kwargs):
        process_args.append(args[0] if args else kwargs.get("args"))
        raise AssertionError("Bootstrap should use its mocked HTTP transport")

    def successful_bootstrap(request):
        seen_requests.append(request)
        secret_id = json.loads(request.content)["BootstrapSecret"]
        return httpx.Response(200, json=_admin_response(secret_id))

    monkeypatch.setattr(subprocess, "run", reject_process)
    monkeypatch.setattr(subprocess, "Popen", reject_process)
    bootstrapper, _, _ = _make_bootstrapper(
        monkeypatch,
        credential_file,
        httpx.MockTransport(successful_bootstrap),
    )
    try:
        credential = bootstrapper.ensure_bootstrapped()
        for request in seen_requests:
            assert credential.secret_id not in str(request.url)
        assert process_args == []
    finally:
        bootstrapper.close()
