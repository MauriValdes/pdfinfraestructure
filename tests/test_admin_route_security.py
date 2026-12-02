"""Static contracts preventing public routing to MS3 administrative endpoints."""

import re

from tests.test_compose_project_isolation import (
    ASYNC_COMPOSE,
    INTEGRATION_COMPOSE,
    _labels,
    _service_block,
    _source,
)


PUBLIC_GATEWAYS = (
    (INTEGRATION_COMPOSE, "gateway-service", "traefik.http.routers.ms1-public.rule="),
    (ASYNC_COMPOSE, "gateway-service", "traefik.http.routers.async-ms1.rule="),
)


def _compose_environment(service):
    block = re.search(
        r"(?ms)^    environment:\s*\n((?:^      .*\n?)+)",
        service,
    )
    assert block is not None
    return block.group(1)


def _network_values(service):
    block = re.search(
        r"(?ms)^    networks:\s*\n((?:^      - .*\n?)+)",
        service,
    )
    assert block is not None
    return set(re.findall(r"(?m)^      - ([A-Za-z0-9_-]+)\s*$", block.group(1)))


def test_public_gateway_rules_exclude_admin_and_keep_other_public_paths():
    for compose_path, gateway_name, rule_prefix in PUBLIC_GATEWAYS:
        source = _source(compose_path)
        rule = next(
            label[len(rule_prefix) :]
            for label in _labels(source, gateway_name)
            if label.startswith(rule_prefix)
        )
        assert "PathPrefix(`/`)" in rule
        assert "!PathPrefix(`/admin`)" in rule


def test_ms3_is_not_published_or_routed_directly_and_internal_path_remains():
    for compose_path, gateway_name, _ in PUBLIC_GATEWAYS:
        source = _source(compose_path)
        crud = _service_block(source, "crud-service")
        gateway = _service_block(source, gateway_name)

        assert not re.search(r"(?m)^    ports:\s*$", crud)
        assert not re.search(r"(?m)^    labels:\s*$", crud)
        assert "crud-service" in _compose_environment(gateway)
        assert _network_values(crud) & _network_values(gateway)


def test_http_test_gateway_remains_loopback_only_and_ms3_unpublished():
    root = INTEGRATION_COMPOSE.parents[0]
    source = (root / "docker-compose.http-test.yml").read_text(encoding="utf-8")
    gateway = _service_block(source, "gateway-service")
    crud = _service_block(source, "crud-service")

    assert re.search(r'(?m)^\s+- "127\.0\.0\.1:\$\{HTTP_TEST_HOST_PORT:-18080\}:8000"\s*$', gateway)
    assert not re.search(r"(?m)^    ports:\s*$", crud)
