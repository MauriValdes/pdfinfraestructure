"""RED contracts for opt-in online maintenance in the canonical Compose stack."""

import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.integration.yml"
PRIVILEGE_MATRIX = ROOT / "tests" / "mongo_privileges" / "roles.json"
EXPECTED_EXISTING_SERVICES = {
    "traefik-public",
    "traefik-internal",
    "docker-socket-proxy",
    "consul",
    "db",
    "extract-service",
    "crud-service",
    "worker",
    "gateway-service",
    "controller",
    "offline",
    "external",
}


def _source(path=COMPOSE):
    return path.read_text(encoding="utf-8")


def _root_section(source, name):
    lines = source.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if re.fullmatch(rf"{re.escape(name)}:\s*", line)),
        None,
    )
    assert start is not None, f"Compose root section {name!r} is missing"
    end = start + 1
    while end < len(lines) and (not lines[end] or lines[end][0].isspace()):
        end += 1
    return "\n".join(lines[start + 1 : end])


def _service_names(source):
    return set(
        re.findall(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", _root_section(source, "services"))
    )


def _service_block(source, service):
    lines = _root_section(source, "services").splitlines()
    start = next(
        (i for i, line in enumerate(lines) if re.fullmatch(rf"  {re.escape(service)}:\s*", line)),
        None,
    )
    assert start is not None, f"Compose service {service!r} is missing"
    end = start + 1
    while end < len(lines) and not re.fullmatch(r"  [A-Za-z0-9_-]+:\s*", lines[end]):
        end += 1
    return "\n".join(lines[start + 1 : end])


def _nested_block(service_block, name):
    lines = service_block.splitlines()
    start = next(
        (
            i
            for i, line in enumerate(lines)
            if re.fullmatch(rf"    {re.escape(name)}:\s*", line)
        ),
        None,
    )
    assert start is not None, f"service must declare {name}"
    end = start + 1
    while end < len(lines):
        line = lines[end]
        if line and (not line[0].isspace() or len(line) - len(line.lstrip()) <= 4):
            break
        end += 1
    return "\n".join(lines[start + 1 : end])


def _list_values(service_block, name):
    block = _nested_block(service_block, name)
    return re.findall(r"(?m)^\s+-\s*(.+?)\s*$", block)


def _environment(service_block):
    block = _nested_block(service_block, "environment")
    values = {}
    for line in block.splitlines():
        match = re.match(r"^\s{6}([A-Za-z_][A-Za-z0-9_]*):\s*(.*?)\s*$", line)
        if match:
            values[match.group(1)] = match.group(2).strip("\"'")
    return values


def test_maintenance_is_opt_in_and_disabled_by_default():
    maintenance = _service_block(_source(), "maintenance")

    assert re.search(r'(?m)^    profiles:\s*\["maintenance"\]\s*$', maintenance)
    environment = _environment(maintenance)
    assert environment.get("MAINTENANCE_ENABLED") == "${MAINTENANCE_ENABLED:-false}"


def test_maintenance_reuses_ms3_image_build_and_existing_entrypoint():
    source = _source()
    maintenance = _service_block(source, "maintenance")
    crud = _service_block(source, "crud-service")

    maintenance_image = re.search(r"(?m)^    image:\s*(\S+)\s*$", maintenance)
    crud_image = re.search(r"(?m)^    image:\s*(\S+)\s*$", crud)
    assert maintenance_image is not None
    assert crud_image is not None
    assert maintenance_image.group(1) == crud_image.group(1)
    assert _nested_block(maintenance, "build") == _nested_block(crud, "build")
    assert re.search(
        r'(?m)^    command:\s*\["uv", "run", "--no-sync", "python", "-m", '
        r'"src\.maintenance\.entrypoint"\]\s*$',
        maintenance,
    )


def test_maintenance_has_no_http_exposure_routing_or_docker_socket():
    maintenance = _service_block(_source(), "maintenance")

    assert not re.search(r"(?m)^    ports:\s*$", maintenance)
    assert not re.search(r"(?m)^    labels:\s*$", maintenance)
    assert not re.search(r"(?i)/var/run/docker\.sock|docker\.sock", maintenance)


def test_maintenance_isolated_from_http_worker_consul_and_ms2():
    maintenance = _service_block(_source(), "maintenance")

    assert set(_list_values(maintenance, "networks")) == {"db_net"}
    depends_on = _nested_block(maintenance, "depends_on")
    assert re.search(r"(?m)^\s{6}db:\s*$", depends_on)
    assert not re.search(r"(?i)\b(consul|extract-service|worker|crud-service|gateway-service|traefik)", depends_on)


def test_maintenance_uses_existing_application_mongo_identity_and_database():
    source = _source()
    maintenance = _environment(_service_block(source, "maintenance"))
    crud = _environment(_service_block(source, "crud-service"))
    matrix = json.loads(PRIVILEGE_MATRIX.read_text(encoding="utf-8"))
    application = matrix["identities"]["application"]

    assert application["users"] == ["pdf_ms3_app"]
    assert "maintenance" in application["purpose"].lower()
    assert maintenance["MONGO_URL"] == crud["MONGO_URL"]
    assert maintenance["MONGO_DB_DEV"] == crud["MONGO_DB_DEV"] == "${MONGO_DB_DEV:-pdf_database_dev}"
    assert "MONGO_TEST_URL" not in maintenance
    assert "ROOT" not in maintenance["MONGO_URL"].upper()


def test_maintenance_preserves_existing_integration_services_and_key_contracts():
    source = _source()

    assert _service_names(source) == EXPECTED_EXISTING_SERVICES | {
        "maintenance",
        "controller",
        "offline",
        "external",
    }
    database = _service_block(source, "db")
    crud = _service_block(source, "crud-service")
    gateway = _service_block(source, "gateway-service")
    assert "image: mongo:8.0" in database
    assert "mongo_data:/data/db" in _list_values(database, "volumes")
    assert "condition: service_healthy" in crud
    assert "build:" in crud
    assert "proxy_public" in _list_values(gateway, "networks")
