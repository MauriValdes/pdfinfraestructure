"""RED contracts for matching the canonical Compose stack to the isolation adapter."""

from tests.test_compose_project_isolation import (
    INTEGRATION_COMPOSE,
    _root_section,
    _service_block,
    _source,
)
import re


def _network_names(source):
    return set(
        re.findall(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", _root_section(source, "networks"))
    )


def _network_attachments(service):
    block = re.search(
        r"(?ms)^    networks:\s*\n((?:^      - .*\n?)+)",
        service,
    )
    assert block is not None, "service must declare its network attachments"
    return set(re.findall(r"(?m)^      - ([A-Za-z0-9_-]+)\s*$", block.group(1)))


def test_canonical_compose_declares_adapter_control_and_offline_resources():
    source = _source(INTEGRATION_COMPOSE)
    services = {
        "controller",
        "offline",
        "external",
        "crud-service",
        "maintenance",
        "db",
    }
    assert services.issubset(
        set(re.findall(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", _root_section(source, "services")))
    )
    assert {"db_net", "mongo_control", "mongo_offline", "mongo_external"}.issubset(
        _network_names(source)
    )
    assert re.search(r'(?m)^    profiles:\s*\["controller"\]\s*$', _service_block(source, "controller"))
    assert re.search(r'(?m)^    profiles:\s*\["offline"\]\s*$', _service_block(source, "offline"))
    assert re.search(r'(?m)^    profiles:\s*\["offline"\]\s*$', _service_block(source, "external"))
    assert _network_attachments(_service_block(source, "db")) == {
        "db_net",
        "mongo_control",
    }
    assert _network_attachments(_service_block(source, "controller")) == {
        "mongo_control"
    }
    assert _network_attachments(_service_block(source, "offline")) == {
        "mongo_offline"
    }
    assert _network_attachments(_service_block(source, "external")) == {
        "mongo_external"
    }

    db = _service_block(source, "db")
    assert not re.search(r"(?m)^    ports:\s*$", db)
    networks = _root_section(source, "networks")
    for name in ("mongo_offline", "mongo_external"):
        block = re.search(
            rf"(?ms)^  {name}:\s*\n(.*?)(?=^  [A-Za-z0-9_-]+:|\Z)",
            networks,
        )
        assert block is not None
        assert re.search(r"(?m)^\s{4}internal:\s*true\s*$", block.group(1))


def test_every_online_writer_has_exact_allowed_networks_and_operational_probe():
    source = _source(INTEGRATION_COMPOSE)

    allowed_networks = {
        "crud-service": {"db_net", "app_net", "proxy_internal"},
        "worker": {"db_net", "proxy_internal"},
        "maintenance": {"db_net"},
    }
    for name, allowed in allowed_networks.items():
        service = _service_block(source, name)
        assert _network_attachments(service) == allowed
        assert "./scripts/mongo_network_probe.py:/opt/pdfinfra_mongo_probe.py:ro" in service
        assert "/opt/pdfinfra_mongo_probe.py" in service
        assert "supervise" in service
        assert (
            'entrypoint: ["uv", "run", "--no-sync", "python", '
            '"/opt/pdfinfra_mongo_probe.py", "supervise"]'
        ) in service
        if name == "crud-service":
            assert re.search(
                r'(?m)^    command:\s*\["uv", "run", "--no-sync", "uvicorn", "src\.main:app", "--host", "0\.0\.0\.0", "--port", "8000"\]\s*$',
                service,
            )


def test_worker_is_explicitly_enabled_and_uses_the_canonical_ms3_runtime():
    source = _source(INTEGRATION_COMPOSE)
    worker = _service_block(source, "worker")
    crud = _service_block(source, "crud-service")

    assert re.search(
        r"(?m)^    image:\s*\$\{COMPOSE_PROJECT_NAME:-pdfinfraestructure\}-crud-service\s*$",
        worker,
    )
    assert re.search(
        r'(?m)^    command:\s*\["uv", "run", "--no-sync", "python", "-m", "src\.worker"\]\s*$',
        worker,
    )
    assert re.search(r'(?m)^      PDF_WORKER_ENABLED:\s*"true"\s*$', worker)
    assert re.search(
        r'(?m)^      MONGO_URL:\s*"\$\{MONGO_WORKER_URL_DOCKER:\?Defina MONGO_WORKER_URL_DOCKER en el archivo \.env\}"\s*$',
        worker,
    )
    env_example = (INTEGRATION_COMPOSE.parent / ".env.example").read_text(encoding="utf-8")
    assert "MONGO_URL_DOCKER=mongodb://pdf_ms3_app:CAMBIAR_PASSWORD_APP@db:27017/pdf_database_dev?authSource=pdf_database_dev&appName=pdfcrudservice" in env_example
    assert "MONGO_WORKER_URL_DOCKER=mongodb://pdf_ms3_app:CAMBIAR_PASSWORD_APP@db:27017/pdf_database_dev?authSource=pdf_database_dev&appName=pdf-worker" in env_example
    assert re.search(
        r'(?m)^      MONGO_INSPECTOR_URL:\s*"\$\{MONGO_INSPECTOR_URL_DOCKER:\?Defina MONGO_INSPECTOR_URL_DOCKER en el archivo \.env\}"\s*$',
        worker,
    )
    assert re.search(
        r"(?m)^      EXTRACT_SERVICE_URL:\s*\$\{EXTRACT_SERVICE_URL_DOCKER:-http://traefik-internal:8080\}\s*$",
        worker,
    )
    assert "./scripts/mongo_network_probe.py:/opt/pdfinfra_mongo_probe.py:ro" in worker
    assert "supervise" in worker
    assert "./scripts/mongo_network_probe.py:/opt/pdfinfra_mongo_probe.py:ro" in crud
    assert "integration_ms2" not in _network_attachments(worker)
    assert "proxy_internal" in _network_attachments(worker)


def test_integrated_mongo_bootstraps_scoped_roles_and_authenticates_readiness():
    source = _source(INTEGRATION_COMPOSE)
    database = _service_block(source, "db")

    assert re.search(
        r"(?m)^      PROVISION_MONGO_ROLE_MATRIX_JSON:\s*\$\{PROVISION_MONGO_ROLE_MATRIX_JSON:\?.+\}$",
        database,
    )
    assert re.search(
        r"(?m)^      PROVISION_MONGO_CONFIG_JSON:\s*\$\{PROVISION_MONGO_CONFIG_JSON:\?.+\}$",
        database,
    )
    assert re.search(
        r"(?m)^      PROVISION_MONGO_PASSWORDS_JSON:\s*\$\{PROVISION_MONGO_PASSWORDS_JSON:\?.+\}$",
        database,
    )
    assert (
        "./tests/mongo_restore_b5/init-provisioned-roles.js:"
        "/docker-entrypoint-initdb.d/10-integrated-roles.js:ro"
    ) in database
    assert "./scripts/provision_mongo_users.js:/fixture/provision_mongo_users.js:ro" in database
    assert "process.env.MONGO_INITDB_ROOT_USERNAME" in database
    assert "process.env.MONGO_INITDB_ROOT_PASSWORD" in database
    assert "admin.runCommand" in database
