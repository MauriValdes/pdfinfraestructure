"""Unit contracts for idempotent Consul ACL identity provisioning."""

import importlib
import json
import os
from pathlib import Path
import uuid

import certifi
import httpx
import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
POLICY_DIR = REPOSITORY_ROOT / "consul" / "policies"
CONSUL_URL = "https://consul.test:8501"
ADMIN_SECRET = "test-only-admin-secret"
IDENTITIES = {
    "agent": ("consul-agent", "consul-agent.hcl", "consul-agent.token"),
    "ms2": ("ms2-registration", "ms2-registration.hcl", "ms2-registration.token"),
    "traefik": (
        "traefik-catalog-read",
        "traefik-catalog-read.hcl",
        "traefik-catalog-read.token",
    ),
}
POLICY_IDS = {
    name: f"policy-id-{name}"
    for name, _, _ in IDENTITIES.values()
}


def _provisioning_api():
    try:
        module = importlib.import_module("scripts.consul_acl_provisioning")
    except ModuleNotFoundError as exc:
        if exc.name in {"scripts", "scripts.consul_acl_provisioning"}:
            pytest.fail("Missing scripts.consul_acl_provisioning.ConsulACLProvisioner")
        raise

    try:
        bootstrap_module = importlib.import_module("scripts.consul_admin_bootstrap")
        return (
            module.ConsulACLProvisioner,
            module.ConsulRuntimeCredentials,
            module.ConsulProvisioningError,
            bootstrap_module.ConsulAdminCredential,
        )
    except AttributeError as exc:
        pytest.fail(f"Consul ACL provisioning public contract is incomplete: {exc}")


def _make_provisioner(
    credential_dir: Path,
    transport: httpx.BaseTransport,
):
    provisioner_class, result_class, error_class, admin_class = _provisioning_api()
    return (
        provisioner_class(
            consul_url=CONSUL_URL,
            ca_file=certifi.where(),
            admin_credential=admin_class(ADMIN_SECRET),
            credential_dir=credential_dir,
            policy_dir=POLICY_DIR,
            timeout=5.0,
            transport=transport,
        ),
        result_class,
        error_class,
    )


def _read_policy(name: str, filename: str) -> dict:
    return {
        "ID": POLICY_IDS[name],
        "Name": name,
        "Rules": (POLICY_DIR / filename).read_text(encoding="utf-8").strip(),
    }


def _identity_alias(policy_name: str) -> str:
    return next(alias for alias, values in IDENTITIES.items() if values[0] == policy_name)


def _token_self(secret_id: str, alias: str) -> dict:
    policy_name = IDENTITIES[alias][0]
    return {
        "AccessorID": f"accessor-{alias}",
        "SecretID": secret_id,
        "Policies": [{"ID": POLICY_IDS[policy_name], "Name": policy_name}],
    }


def test_provision_creates_three_exact_policies_and_exclusive_runtime_tokens(
    tmp_path: Path,
):
    requests = []
    created_tokens = {}

    def consul_api(request):
        requests.append(request)
        assert request.headers["X-Consul-Token"] == ADMIN_SECRET

        if request.method == "GET" and request.url.path.startswith(
            "/v1/acl/policy/name/"
        ):
            return httpx.Response(404)
        if request.method == "PUT" and request.url.path == "/v1/acl/policy":
            body = json.loads(request.content)
            name = body["Name"]
            filename = IDENTITIES[next(k for k, v in IDENTITIES.items() if v[0] == name)][1]
            assert body["Rules"] == (POLICY_DIR / filename).read_text(encoding="utf-8").strip()
            return httpx.Response(
                200,
                json={"ID": POLICY_IDS[name], "Name": name, "Rules": body["Rules"]},
            )
        if request.method == "PUT" and request.url.path == "/v1/acl/token":
            body = json.loads(request.content)
            assert len(body["Policies"]) == 1
            policy_id = body["Policies"][0]["ID"]
            policy_name = next(
                name for name, value in POLICY_IDS.items() if value == policy_id
            )
            alias = _identity_alias(policy_name)
            assert str(uuid.UUID(body["SecretID"])) == body["SecretID"]
            created_tokens[alias] = body["SecretID"]
            return httpx.Response(200, json=_token_self(body["SecretID"], alias))
        if request.method == "PUT" and request.url.path == "/v1/agent/token/agent":
            body = json.loads(request.content)
            assert body == {"Token": created_tokens["agent"]}
            return httpx.Response(200)
        pytest.fail(f"Unexpected Consul API request: {request.method} {request.url.path}")

    provisioner, result_class, _ = _make_provisioner(
        tmp_path / "runtime-credentials",
        httpx.MockTransport(consul_api),
    )
    try:
        credentials = provisioner.provision()
    finally:
        provisioner.close()

    assert isinstance(credentials, result_class)
    assert {
        "agent": credentials.agent_token,
        "ms2": credentials.ms2_token,
        "traefik": credentials.traefik_token,
    } == created_tokens
    assert set(created_tokens) == set(IDENTITIES)
    assert len(set(created_tokens.values())) == 3
    assert ADMIN_SECRET not in created_tokens.values()
    assert sum(request.url.path == "/v1/acl/token" for request in requests) == 3
    assert sum(request.url.path == "/v1/agent/token/agent" for request in requests) == 1
    if os.name == "posix":
        for _, _, filename in IDENTITIES.values():
            assert (
                (tmp_path / "runtime-credentials" / filename).stat().st_mode & 0o777
            ) == 0o600


def test_repeat_provision_reuses_saved_tokens_and_does_not_duplicate_them(
    tmp_path: Path,
):
    credential_dir = tmp_path / "runtime-credentials"
    tokens_by_name = {}
    token_creates = []
    policy_creates = []
    agent_updates = []

    def consul_api(request):
        if request.method == "GET" and request.url.path.startswith(
            "/v1/acl/policy/name/"
        ):
            assert request.headers["X-Consul-Token"] == ADMIN_SECRET
            name = request.url.path.rsplit("/", 1)[-1]
            filename = next(value[1] for value in IDENTITIES.values() if value[0] == name)
            return httpx.Response(200, json=_read_policy(name, filename))
        if request.method == "PUT" and request.url.path == "/v1/acl/policy":
            policy_creates.append(json.loads(request.content))
            pytest.fail("Existing policies must not be duplicated")
        if request.method == "GET" and request.url.path == "/v1/acl/token/self":
            alias = next(
                alias for alias, secret in tokens_by_name.items()
                if request.headers.get("X-Consul-Token") == secret
            )
            return httpx.Response(
                200,
                json=_token_self(tokens_by_name[alias], alias),
            )
        if request.method == "PUT" and request.url.path == "/v1/acl/token":
            assert request.headers["X-Consul-Token"] == ADMIN_SECRET
            body = json.loads(request.content)
            token_creates.append(body)
            policy_name = next(
                name for name, policy_id in POLICY_IDS.items()
                if body["Policies"] == [{"ID": policy_id}]
            )
            alias = _identity_alias(policy_name)
            tokens_by_name[alias] = body["SecretID"]
            return httpx.Response(200, json=_token_self(body["SecretID"], alias))
        if request.method == "PUT" and request.url.path == "/v1/agent/token/agent":
            assert request.headers["X-Consul-Token"] == ADMIN_SECRET
            agent_updates.append(json.loads(request.content)["Token"])
            return httpx.Response(200)
        pytest.fail(f"Unexpected Consul API request: {request.method} {request.url.path}")

    for _ in range(2):
        provisioner, _, _ = _make_provisioner(
            credential_dir,
            httpx.MockTransport(consul_api),
        )
        try:
            credentials = provisioner.provision()
        finally:
            provisioner.close()

    assert len(token_creates) == 3
    assert policy_creates == []
    assert credentials.agent_token == tokens_by_name["agent"]
    assert credentials.ms2_token == tokens_by_name["ms2"]
    assert credentials.traefik_token == tokens_by_name["traefik"]
    assert agent_updates == [tokens_by_name["agent"]] * 2
    assert all((credential_dir / filename).is_file() for _, _, filename in IDENTITIES.values())


def test_partial_provisioning_reuses_existing_valid_identity_and_creates_missing_ones(
    tmp_path: Path,
):
    credential_dir = tmp_path / "runtime-credentials"
    credential_dir.mkdir()
    existing_agent = "test-only-existing-agent-token"
    (credential_dir / IDENTITIES["agent"][2]).write_text(
        existing_agent + "\n",
        encoding="utf-8",
    )
    token_creates = []
    agent_updates = []

    def consul_api(request):
        if request.method == "GET" and request.url.path.startswith(
            "/v1/acl/policy/name/"
        ):
            assert request.headers["X-Consul-Token"] == ADMIN_SECRET
            name = request.url.path.rsplit("/", 1)[-1]
            filename = next(value[1] for value in IDENTITIES.values() if value[0] == name)
            return httpx.Response(200, json=_read_policy(name, filename))
        if request.method == "GET" and request.url.path == "/v1/acl/token/self":
            assert request.headers["X-Consul-Token"] == existing_agent
            return httpx.Response(200, json=_token_self(existing_agent, "agent"))
        if request.method == "PUT" and request.url.path == "/v1/acl/token":
            assert request.headers["X-Consul-Token"] == ADMIN_SECRET
            body = json.loads(request.content)
            policy_name = next(
                name for name, policy_id in POLICY_IDS.items()
                if body["Policies"] == [{"ID": policy_id}]
            )
            alias = _identity_alias(policy_name)
            token_creates.append(alias)
            return httpx.Response(200, json=_token_self(body["SecretID"], alias))
        if request.method == "PUT" and request.url.path == "/v1/agent/token/agent":
            assert request.headers["X-Consul-Token"] == ADMIN_SECRET
            agent_updates.append(json.loads(request.content)["Token"])
            return httpx.Response(200)
        pytest.fail(f"Unexpected Consul API request: {request.method} {request.url.path}")

    provisioner, _, _ = _make_provisioner(
        credential_dir,
        httpx.MockTransport(consul_api),
    )
    try:
        credentials = provisioner.provision()
    finally:
        provisioner.close()

    assert credentials.agent_token == existing_agent
    assert token_creates == ["ms2", "traefik"]
    assert agent_updates == [existing_agent]
    assert (credential_dir / IDENTITIES["agent"][2]).read_text(encoding="utf-8").strip() == existing_agent


def test_existing_policy_with_different_rules_fails_closed_before_token_creation(
    tmp_path: Path,
):
    requests = []

    def inconsistent_policy(request):
        requests.append(request)
        assert request.headers["X-Consul-Token"] == ADMIN_SECRET
        if request.method == "GET" and request.url.path.startswith(
            "/v1/acl/policy/name/"
        ):
            name = request.url.path.rsplit("/", 1)[-1]
            policy = _read_policy(name, next(value[1] for value in IDENTITIES.values() if value[0] == name))
            if name == "consul-agent":
                policy["Rules"] = 'node_prefix "" { policy = "write" }'
            return httpx.Response(200, json=policy)
        pytest.fail("Provisioning must stop on policy drift")

    provisioner, _, error_class = _make_provisioner(
        tmp_path / "runtime-credentials",
        httpx.MockTransport(inconsistent_policy),
    )
    try:
        with pytest.raises(error_class) as error:
            provisioner.provision()
    finally:
        provisioner.close()

    assert any(request.url.path.startswith("/v1/acl/policy/name/") for request in requests)
    assert ADMIN_SECRET not in str(error.value)
    assert not any(request.url.path == "/v1/acl/token" for request in requests)


def test_existing_runtime_token_with_wrong_policy_is_not_replaced(
    tmp_path: Path,
):
    credential_dir = tmp_path / "runtime-credentials"
    credential_dir.mkdir()
    invalid_secret = "test-only-wrong-policy-token"
    (credential_dir / IDENTITIES["ms2"][2]).write_text(
        invalid_secret + "\n",
        encoding="utf-8",
    )
    requests = []

    def wrong_identity(request):
        requests.append(request)
        if request.method == "GET" and request.url.path.startswith(
            "/v1/acl/policy/name/"
        ):
            assert request.headers["X-Consul-Token"] == ADMIN_SECRET
            name = request.url.path.rsplit("/", 1)[-1]
            filename = next(value[1] for value in IDENTITIES.values() if value[0] == name)
            return httpx.Response(200, json=_read_policy(name, filename))
        if request.method == "GET" and request.url.path == "/v1/acl/token/self":
            assert request.headers["X-Consul-Token"] == invalid_secret
            return httpx.Response(
                200,
                json={
                    "AccessorID": "wrong-accessor",
                    "SecretID": invalid_secret,
                    "Policies": [
                        {"ID": POLICY_IDS["consul-agent"], "Name": "consul-agent"}
                    ],
                },
            )
        pytest.fail("Invalid runtime identity must not be silently replaced")

    provisioner, _, error_class = _make_provisioner(
        credential_dir,
        httpx.MockTransport(wrong_identity),
    )
    try:
        with pytest.raises(error_class) as error:
            provisioner.provision()
    finally:
        provisioner.close()

    assert (credential_dir / IDENTITIES["ms2"][2]).read_text(
        encoding="utf-8"
    ).strip() == invalid_secret
    assert invalid_secret not in str(error.value)
    assert not any(request.url.path == "/v1/acl/token" for request in requests)
