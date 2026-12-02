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
        "maintenance": {"db_net"},
    }
    for name, allowed in allowed_networks.items():
        service = _service_block(source, name)
        assert _network_attachments(service) == allowed
        assert "./scripts/mongo_network_probe.py:/opt/pdfinfra_mongo_probe.py:ro" in service
        assert "/opt/pdfinfra_mongo_probe.py" in service
        assert "supervise" in service
