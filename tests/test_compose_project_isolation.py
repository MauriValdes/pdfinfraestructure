"""Static contracts for project-scoped Compose resources and Docker networks."""

from pathlib import Path
import re


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
INTEGRATION_COMPOSE = REPOSITORY_ROOT / "docker-compose.integration.yml"
ASYNC_COMPOSE = REPOSITORY_ROOT / "docker-compose.async-processing.yml"


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _root_section(source: str, name: str) -> str:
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
        if lines[end] and not lines[end][0].isspace():
            break
        end += 1
    return "\n".join(lines[start + 1 : end])


def _service_block(source: str, name: str) -> str:
    services = _root_section(source, "services").splitlines()
    start = next(
        (
            index for index, line in enumerate(services)
            if re.fullmatch(rf"  {re.escape(name)}:\s*", line)
        ),
        None,
    )
    assert start is not None, f"Compose service {name!r} is missing"
    end = start + 1
    while end < len(services) and not re.fullmatch(
        r"  [A-Za-z0-9_-]+:\s*", services[end]
    ):
        end += 1
    return "\n".join(services[start + 1 : end])


def _labels(source: str, service: str) -> list[str]:
    block = _service_block(source, service)
    labels = re.search(r"(?ms)^    labels:\s*\n((?:^      .*\n?)+)", block)
    assert labels is not None, f"{service} must declare its Traefik labels"
    return re.findall(r'^\s+- "([^"]+)"\s*$', labels.group(1), re.MULTILINE)


def _command_args(source: str, service: str) -> list[str]:
    block = _service_block(source, service)
    command = re.search(r"(?ms)^    command:\s*\n((?:^      .*\n?)+)", block)
    assert command is not None, f"{service} must declare command arguments"
    return re.findall(r'^\s+- "([^"]+)"\s*$', command.group(1), re.MULTILINE)


def test_compose_projects_can_be_overridden_without_hardcoded_project_names():
    integration = _source(INTEGRATION_COMPOSE)
    asynchronous = _source(ASYNC_COMPOSE)

    assert re.search(
        r"(?m)^name:\s*\$\{COMPOSE_PROJECT_NAME:-pdfinfraestructure\}\s*$",
        integration,
    )
    assert re.search(
        r"(?m)^name:\s*\$\{COMPOSE_PROJECT_NAME:-pdf-async-processing\}\s*$",
        asynchronous,
    )


def test_compose_networks_are_project_scoped_and_keep_segmentation():
    for compose_path in (INTEGRATION_COMPOSE, ASYNC_COMPOSE):
        source = _source(compose_path)
        networks = _root_section(source, "networks")
        assert not re.search(r"(?m)^\s{4}name:\s*", networks), (
            f"{compose_path.name} must use Compose's project-scoped network names"
        )

    integration = _source(INTEGRATION_COMPOSE)
    integration_networks = _root_section(integration, "networks")
    for logical_name in ("proxy_internal", "integration_ms2", "db_net"):
        block = re.search(
            rf"(?ms)^  {logical_name}:\s*\n(.*?)(?=^  [A-Za-z0-9_-]+:|\Z)",
            integration_networks,
        )
        assert block is not None
        assert re.search(r"(?m)^\s{4}internal:\s*true\s*$", block.group(1))

    asynchronous = _source(ASYNC_COMPOSE)
    async_networks = _root_section(asynchronous, "networks")
    for logical_name in ("integration_ms2", "integration_db"):
        block = re.search(
            rf"(?ms)^  {logical_name}:\s*\n(.*?)(?=^  [A-Za-z0-9_-]+:|\Z)",
            async_networks,
        )
        assert block is not None
        assert re.search(r"(?m)^\s{4}internal:\s*true\s*$", block.group(1))


def test_docker_provider_network_labels_match_project_scoped_networks():
    integration = _source(INTEGRATION_COMPOSE)
    integration_labels = _labels(integration, "gateway-service")
    assert (
        "traefik.docker.network="
        "${COMPOSE_PROJECT_NAME:-pdfinfraestructure}_proxy_public"
    ) in integration_labels

    asynchronous = _source(ASYNC_COMPOSE)
    expected_labels = {
        "extract-service": (
            "traefik.docker.network="
            "${COMPOSE_PROJECT_NAME:-pdf-async-processing}_integration_ms2"
        ),
        "gateway-service": (
            "traefik.docker.network="
            "${COMPOSE_PROJECT_NAME:-pdf-async-processing}_integration_public"
        ),
    }
    for service, expected in expected_labels.items():
        assert expected in _labels(asynchronous, service)

    internal = _service_block(integration, "traefik-internal")
    assert "--providers.consulcatalog=true" in internal
    assert "--providers.docker=true" not in internal


def test_persistent_volume_names_are_project_scoped_and_keep_legacy_defaults():
    integration = _source(INTEGRATION_COMPOSE)
    integration_volumes = _root_section(integration, "volumes")
    assert re.search(
        r"(?m)^    name:\s*\$\{COMPOSE_PROJECT_NAME:-pdfinfraestructure\}_mongo_data\s*$",
        re.search(r"(?ms)^  mongo_data:\s*\n(.*?)(?=^  [A-Za-z0-9_-]+:|\Z)",
                  integration_volumes).group(1),
    )
    assert re.search(
        r"(?m)^    name:\s*\$\{COMPOSE_PROJECT_NAME:-pdfinfraestructure\}_consul_data\s*$",
        re.search(r"(?ms)^  consul_data:\s*\n(.*?)(?=^  [A-Za-z0-9_-]+:|\Z)",
                  integration_volumes).group(1),
    )

    asynchronous = _source(ASYNC_COMPOSE)
    async_volumes = _root_section(asynchronous, "volumes")
    assert "integration_mongo_data:" in async_volumes
    assert not re.search(
        r"(?ms)^  integration_mongo_data:\s*\n\s+name:",
        async_volumes,
    )


def test_affected_compose_files_do_not_pin_container_names():
    for compose_path in (INTEGRATION_COMPOSE, ASYNC_COMPOSE):
        assert not re.search(r"(?m)^\s{4}container_name\s*:", _source(compose_path)), (
            f"{compose_path.name} must not reserve global container names"
        )


def test_every_docker_provider_is_scoped_to_its_compose_project():
    cases = (
        (
            INTEGRATION_COMPOSE,
            "traefik-public",
            "public",
            "${COMPOSE_PROJECT_NAME:-pdfinfraestructure}",
        ),
        (
            ASYNC_COMPOSE,
            "traefik-internal",
            "integration-internal",
            "${COMPOSE_PROJECT_NAME:-pdf-async-processing}",
        ),
        (
            ASYNC_COMPOSE,
            "traefik-public",
            "integration-public",
            "${COMPOSE_PROJECT_NAME:-pdf-async-processing}",
        ),
    )
    for compose_path, service, scope, project in cases:
        args = _command_args(_source(compose_path), service)
        constraints = next(
            arg for arg in args if arg.startswith("--providers.docker.constraints=")
        )
        assert constraints == (
            "--providers.docker.constraints="
            f"Label(`proxy.scope`,`{scope}`) && "
            f"Label(`com.docker.compose.project`,`{project}`)"
        )


def test_internal_consul_catalog_provider_remains_unmodified():
    internal = _command_args(_source(INTEGRATION_COMPOSE), "traefik-internal")
    assert "--providers.consulcatalog=true" in internal
    assert not any(arg.startswith("--providers.docker") for arg in internal)
