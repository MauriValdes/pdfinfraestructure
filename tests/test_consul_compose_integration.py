"""Static contracts for integrating the secured Consul service in Compose."""

from pathlib import Path
import re
from urllib.parse import urlsplit

import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = REPOSITORY_ROOT / "docker-compose.integration.yml"
ENV_EXAMPLE = REPOSITORY_ROOT / ".env.example"
GITIGNORE = REPOSITORY_ROOT / ".gitignore"
SERVER_CONFIG = REPOSITORY_ROOT / "consul" / "server.hcl"
CERT_GENERATOR = REPOSITORY_ROOT / "scripts" / "generate_consul_certs.py"
TRAEFIK_CATALOG_POLICY = (
    REPOSITORY_ROOT / "consul" / "policies" / "traefik-catalog-read.hcl"
)
TRAEFIK_FALLBACK_CONFIG = (
    REPOSITORY_ROOT / "traefik" / "internal-fallback.yml"
)
TLS_FILES = ("ca.pem", "consul.pem", "consul-key.pem")
BASE_SERVICES = {
    "traefik-public",
    "traefik-internal",
    "db",
    "extract-service",
    "crud-service",
    "gateway-service",
}


def _compose_source() -> str:
    assert COMPOSE_FILE.is_file(), "Integrated Compose file is missing"
    # Ignore full-line comments so comments cannot satisfy service contracts.
    return "\n".join(
        line for line in COMPOSE_FILE.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def _root_section(name: str) -> str:
    source = _compose_source()
    lines = source.splitlines()
    start = next(
        (
            index for index, line in enumerate(lines)
            if re.fullmatch(rf"{re.escape(name)}:\s*", line)
        ),
        None,
    )
    assert start is not None, f"Compose root section {name!r} is missing"
    end = start + 1
    while end < len(lines):
        line = lines[end]
        if line and not line[0].isspace():
            break
        end += 1
    return "\n".join(lines[start + 1 : end])


def _service_names() -> set[str]:
    return set(
        re.findall(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", _root_section("services"))
    )


def _service_block(name: str) -> str:
    lines = _root_section("services").splitlines()
    header = re.compile(rf"^  {re.escape(name)}:\s*$")
    start = next((i for i, line in enumerate(lines) if header.fullmatch(line)), None)
    assert start is not None, f"Compose service {name!r} is missing"
    end = start + 1
    while end < len(lines):
        if re.fullmatch(r"  [A-Za-z0-9_-]+:\s*", lines[end]):
            break
        end += 1
    return "\n".join(lines[start + 1 : end])


def _property_block(block: str, name: str, *, indent: int = 4) -> str:
    prefix = " " * indent
    lines = block.splitlines()
    start = next(
        (
            i for i, line in enumerate(lines)
            if line.startswith(prefix)
            and re.fullmatch(rf"{prefix}{re.escape(name)}:\s*", line)
        ),
        None,
    )
    if start is None:
        return ""
    end = start + 1
    while end < len(lines):
        line = lines[end]
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        end += 1
    return "\n".join(lines[start + 1 : end])


def _list_values(block: str, name: str) -> list[str]:
    lines = block.splitlines()
    match = next(
        (
            line.strip() for line in lines
            if re.match(rf"^{re.escape(name)}:\s*", line.strip())
        ),
        "",
    )
    inline = match.partition(":")[2].strip()
    if inline.startswith("[") and inline.endswith("]"):
        return [item.strip().strip("'\"") for item in inline[1:-1].split(",")]
    nested = _property_block(block, name)
    values = []
    for line in nested.splitlines():
        value = line.strip()
        if value.startswith("- "):
            values.append(value[2:].strip().strip("'\""))
    return values


def _environment(block: str) -> dict[str, str]:
    nested = _property_block(block, "environment")
    values = {}
    for line in nested.splitlines():
        match = re.match(r"^\s{6}([A-Za-z_][A-Za-z0-9_]*):\s*(.*?)\s*$", line)
        if match:
            values[match.group(1)] = match.group(2).strip("'\"")
    return values


def _command_values(service: str) -> list[str]:
    return _list_values(_service_block(service), "command")


def test_consul_service_uses_the_approved_image_and_normal_agent_config():
    consul = _service_block("consul")

    assert re.search(r"(?m)^\s{4}image:\s*hashicorp/consul:2\.1\.1-ubi\s*$", consul)
    assert "/consul/config/server.hcl" in consul
    assert not re.search(r"(?m)^\s{4}command:.*(?:-dev|agent\s+-dev)", consul)
    assert not re.search(r"(?m)^\s{4}ports\s*:", consul)
    assert not re.search(r"(?m)^\s{4}expose\s*:", consul)

    setup = _service_block("consul-setup")
    assert _list_values(setup, "profiles") == ["setup"]
    assert _list_values(setup, "group_add") == ["${CONSUL_TLS_GID:-1000}"]
    assert _list_values(setup, "volumes") == [".:/opt/setup"]
    assert "https://consul:8501" in setup
    assert not re.search(r"(?m)^\s{4}ports\s*:", setup)


def test_consul_data_is_a_named_persistent_volume():
    consul = _service_block("consul")
    mounts = _list_values(consul, "volumes")
    named_mounts = [
        mount for mount in mounts
        if mount.split(":", 1)[-1].split(":", 1)[0] == "/consul/data"
    ]
    assert len(named_mounts) == 1
    volume_name = named_mounts[0].split(":", 1)[0]
    assert volume_name
    assert re.search(
        rf"(?m)^  {re.escape(volume_name)}:\s*$",
        _root_section("volumes"),
    )


def test_consul_mounts_only_required_tls_files_and_config_read_only():
    consul = _service_block("consul")
    mounts = _list_values(consul, "volumes")
    assert "./consul/server.hcl:/consul/config/server.hcl:ro" in mounts

    for filename in TLS_FILES:
        assert any(
            mount.startswith(f"${{CONSUL_TLS_HOST_DIR}}/{filename}:")
            and mount.endswith(f":/consul/tls/{filename}:ro")
            for mount in mounts
        ), f"Consul TLS artifact {filename} must be mounted read-only"
    assert not any("ca-key.pem" in mount for mount in mounts), (
        "The private CA signing key must not be mounted into the Consul service"
    )

    configured = re.findall(
        r'(?m)^\s*(?:ca_file|cert_file|key_file)\s*=\s*"([^"]+)"',
        SERVER_CONFIG.read_text(encoding="utf-8"),
    )
    assert set(configured) == {f"/consul/tls/{name}" for name in TLS_FILES}


def test_consul_network_is_private_and_connects_only_authorized_components():
    consul = _service_block("consul")
    consul_networks = set(_list_values(consul, "networks"))
    assert "integration_ms2" in consul_networks

    networks = _root_section("networks")
    assert re.search(r"(?m)^  integration_ms2:\s*$", networks)
    network_block = _property_block(networks, "integration_ms2", indent=2)
    assert re.search(r"(?m)^\s{4}internal:\s*true\s*$", network_block)

    assert "integration_ms2" in _list_values(_service_block("extract-service"), "networks")
    assert "integration_ms2" in _list_values(
        _service_block("traefik-internal"), "networks"
    )
    for unrelated in ("db", "crud-service", "gateway-service", "traefik-public"):
        assert "integration_ms2" not in _list_values(
            _service_block(unrelated), "networks"
        )


def test_consul_healthcheck_uses_https_and_the_configured_ca_without_admin_token():
    consul = _service_block("consul")
    healthcheck = _property_block(consul, "healthcheck")
    flattened_healthcheck = " ".join(healthcheck.split())

    assert healthcheck, "Consul must have a healthcheck"
    assert "curl" in flattened_healthcheck
    assert "--fail" in flattened_healthcheck
    assert "--cacert /consul/tls/ca.pem" in flattened_healthcheck
    assert "https://consul:8501/v1/status/leader" in flattened_healthcheck
    assert "/v1/status/leader" in flattened_healthcheck
    assert "--max-time 4" in flattened_healthcheck
    assert 'leader="$$(curl' in flattened_healthcheck
    assert '[ -n "$$leader" ]' in flattened_healthcheck
    assert '[ "$$leader" != \'""\' ]' in flattened_healthcheck
    assert re.search(r"(?m)^\s{6}timeout:\s*5s\s*$", healthcheck)
    assert not re.search(r"(?i)(?:global-management|admin[_-]?token|bootstrap[_-]?token)", healthcheck)


def test_consul_healthcheck_hostname_matches_the_generated_certificate_san():
    healthcheck = _property_block(_service_block("consul"), "healthcheck")
    healthcheck_url = re.search(r"https://[A-Za-z0-9.-]+(?::\d+)?", healthcheck)
    generator = CERT_GENERATOR.read_text(encoding="utf-8")
    certificate_san = re.search(
        r"subjectAltName=DNS:([A-Za-z0-9.-]+)", generator
    )

    assert healthcheck_url is not None
    assert certificate_san is not None
    assert urlsplit(healthcheck_url.group()).hostname == certificate_san.group(1)


def test_ms2_runtime_configuration_matches_its_existing_consul_settings():
    extract = _service_block("extract-service")
    environment = _environment(extract)
    consul_enabled = environment.get("CONSUL_ENABLED", "").lower()
    assert consul_enabled == "true" or consul_enabled == "${consul_enabled:-true}"
    assert "CONSUL_URL" in environment
    assert "https://consul:8501" in environment["CONSUL_URL"]
    assert "${CONSUL_MS2_TOKEN" in environment.get("CONSUL_TOKEN", "")
    assert environment.get("CONSUL_CA_FILE") == "/consul/tls/ca.pem"
    assert "CONSUL_TIMEOUT_SECONDS" in environment

    mounts = _list_values(extract, "volumes")
    assert any(
        mount.endswith("/ca.pem:/consul/tls/ca.pem:ro")
        for mount in mounts
    )


def test_consul_runtime_secrets_are_centralized_without_committing_credentials():
    assert ENV_EXAMPLE.is_file()
    env_text = ENV_EXAMPLE.read_text(encoding="utf-8")
    env_values = {
        key.strip(): value.strip()
        for line in env_text.splitlines()
        if (key := line.partition("=")[0]).strip()
        and not line.lstrip().startswith("#")
        and "=" in line
        for value in [line.partition("=")[2]]
    }
    for name in (
        "CONSUL_TLS_HOST_DIR",
        "CONSUL_URL_DOCKER",
        "CONSUL_ENABLED",
        "CONSUL_MS2_TOKEN",
        "CONSUL_TIMEOUT_SECONDS",
    ):
        assert name in env_values
    assert env_values["CONSUL_TLS_HOST_DIR"] == "./.secrets/consul/tls"
    assert env_values["CONSUL_URL_DOCKER"] == "https://consul:8501"
    assert not env_values["CONSUL_MS2_TOKEN"]
    assert ".secrets/" in GITIGNORE.read_text(encoding="utf-8")

    compose = _compose_source()
    assert compose.count("${CONSUL_MS2_TOKEN") == 1
    assert "${CONSUL_MS2_TOKEN" in _service_block("extract-service")
    assert not re.search(
        r"(?i)(?:CONSUL_ADMIN_TOKEN|CONSUL_BOOTSTRAP_TOKEN|global-management)",
        compose,
    )
    assert not re.search(
        r"(?i)(?:CONSUL_ADMIN_TOKEN|CONSUL_BOOTSTRAP_TOKEN)\s*:\s*\S+",
        compose,
    )


def test_existing_compose_services_and_startup_contracts_are_preserved():
    services = _service_names()
    assert BASE_SERVICES <= services

    assert "mongo_data:/data/db" in _list_values(_service_block("db"), "volumes")
    assert "proxy_internal" in _list_values(
        _service_block("extract-service"), "networks"
    )
    assert "db_net" in _list_values(_service_block("crud-service"), "networks")
    assert "app_net" in _list_values(_service_block("crud-service"), "networks")
    assert "proxy_public" in _list_values(
        _service_block("gateway-service"), "networks"
    )
    assert "consul" not in _list_values(
        _service_block("extract-service"), "depends_on"
    )
    assert "consul" not in _list_values(
        _service_block("crud-service"), "depends_on"
    )
    if "maintenance" in services:
        assert "consul" not in _list_values(
            _service_block("maintenance"), "depends_on"
        )
        assert "integration_ms2" not in _list_values(
            _service_block("maintenance"), "networks"
        )


def test_internal_traefik_uses_secure_restricted_consul_catalog_discovery():
    internal = _service_block("traefik-internal")
    command = _command_values("traefik-internal")
    flattened_command = " ".join(command)
    environment = _environment(internal)

    assert "--providers.consulcatalog=true" in command
    assert "--providers.consulcatalog.endpoint.address=consul:8501" in command
    assert "--providers.consulcatalog.endpoint.scheme=https" in command
    assert (
        "--providers.consulcatalog.endpoint.tls.ca=/consul/tls/ca.pem"
        in command
    )
    assert "--providers.consulcatalog.endpoint.tls.insecureskipverify=false" in command
    assert "--providers.consulcatalog.exposedbydefault=false" in command
    assert "--providers.consulcatalog.strictchecks=passing" in command
    assert environment.get("CONSUL_HTTP_TOKEN") == "${CONSUL_TRAEFIK_TOKEN:-}"
    assert "CONSUL_MS2_TOKEN" not in environment
    assert "CONSUL_ADMIN_TOKEN" not in environment
    assert not re.search(r"(?i)(?:CONSUL_HTTP_TOKEN|endpoint\.token)=\S{8,}", flattened_command)

    mounts = _list_values(internal, "volumes")
    assert any(
        mount.startswith("${CONSUL_TLS_HOST_DIR}/ca.pem:")
        and mount.endswith(":/consul/tls/ca.pem:ro")
        for mount in mounts
    )


def test_internal_consul_discovery_is_limited_to_extract_service_and_contract_route():
    internal = _service_block("traefik-internal")
    command = _command_values("traefik-internal")
    policy = TRAEFIK_CATALOG_POLICY.read_text(encoding="utf-8")

    assert "--providers.consulcatalog.defaultRule=Host(`traefik-internal`) && Method(`POST`) && Path(`/extract`)" in command
    assert re.search(
        r'(?ms)service\s+"extract-service"\s*\{\s*policy\s*=\s*"read"\s*\}',
        policy,
    )
    assert not re.search(r"(?m)^\s*service_(?:prefix|identity)\s*\{", policy)
    assert "--entrypoints.internal.address=:8080" in command
    assert "consul" not in _list_values(internal, "depends_on")


def test_ms2_is_not_discovered_twice_and_internal_traefik_has_no_host_port():
    internal = _service_block("traefik-internal")
    extract = _service_block("extract-service")

    assert "--providers.docker=true" not in _command_values("traefik-internal")
    assert "/var/run/docker.sock:/var/run/docker.sock:ro" not in _list_values(
        internal, "volumes"
    )
    assert not re.search(r"(?m)^\s{4}(?:ports|expose)\s*:", internal)
    assert not re.search(r"(?i)traefik\.", extract), (
        "MS2's Docker labels must not create a duplicate backend"
    )
    assert "proxy_internal" in _list_values(extract, "networks")
    assert "proxy_internal" in _list_values(internal, "networks")


def test_public_traefik_keeps_its_docker_provider_contract():
    public_command = _command_values("traefik-public")
    public = _service_block("traefik-public")

    assert "--providers.docker=true" in public_command
    assert (
        "--providers.docker.endpoint=tcp://docker-socket-proxy:2375"
        in public_command
    )
    assert "--providers.docker.exposedbydefault=false" in public_command
    assert (
        "--providers.docker.constraints=Label(`proxy.scope`,`public`) && "
        "Label(`com.docker.compose.project`,"
        "`${COMPOSE_PROJECT_NAME:-pdfinfraestructure}`)"
    ) in public_command
    assert "--entrypoints.web.address=:8080" in public_command
    assert "--api=false" in public_command
    assert "docker.sock" not in public
    assert "docker_api" in _list_values(public, "networks")
    assert 'user: "65532:65532"' in public
    assert "127.0.0.1:${TRAEFIK_PUBLIC_HOST_PORT:-8080}:8080" in _list_values(
        public, "ports"
    )


def test_internal_traefik_loads_the_file_provider_for_fallback():
    internal = _service_block("traefik-internal")
    command = _command_values("traefik-internal")
    mounts = _list_values(internal, "volumes")

    assert (
        "--providers.file.filename=/etc/traefik/dynamic/internal-fallback.yml"
        in command
    )
    assert (
        "./traefik/internal-fallback.yml:"
        "/etc/traefik/dynamic/internal-fallback.yml:ro"
    ) in mounts
    assert TRAEFIK_FALLBACK_CONFIG.is_file()


def test_file_fallback_is_contract_scoped_empty_and_has_no_retry_middleware():
    config = TRAEFIK_FALLBACK_CONFIG.read_text(encoding="utf-8")

    assert re.search(
        r"(?m)^\s+rule:\s*Host\(`traefik-internal`\)\s*&&\s*Method\(`POST`\)"
        r"\s*&&\s*Path\(`/extract`\)\s*$",
        config,
    )
    assert re.search(r"(?m)^\s+entryPoints:\s*\[internal\]\s*$", config)
    assert re.search(r"(?m)^\s+priority:\s*1\s*$", config)
    assert re.search(r"(?m)^\s+service:\s*extract-empty\s*$", config)
    assert re.search(
        r"(?ms)^\s{4}extract-empty:\s*\n\s+loadBalancer:\s*\n\s+servers:\s*\[\s*\]\s*$",
        config,
    )
    assert not re.search(r"(?i)\bretry\b", config)
