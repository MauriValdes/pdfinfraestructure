"""Regression tests for the production runtime's least-privilege boundaries."""

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.integration.yml"


def _service_block(source: str, name: str) -> str:
    match = re.search(
        rf"(?ms)^  {re.escape(name)}:[ \t]*\n(.*?)(?=^  [A-Za-z0-9_-]+:[ \t]*$|\Z)",
        source,
    )
    assert match is not None, f"Compose service {name!r} is missing"
    return match.group(1)


def test_public_traefik_uses_read_only_scoped_socket_proxy_not_host_socket():
    source = COMPOSE.read_text(encoding="utf-8")
    traefik = _service_block(source, "traefik-public")
    proxy = _service_block(source, "docker-socket-proxy")

    assert not any(
        "/var/run/docker.sock" in line
        for line in traefik.splitlines()
    )
    assert "--providers.docker.endpoint=tcp://docker-socket-proxy:2375" in traefik
    assert "docker_api" in traefik
    assert re.search(r"(?m)^    networks:\s*\n      - docker_api\s*$", proxy)
    assert not re.search(r"(?m)^    ports:", proxy)
    assert not re.search(r"(?m)^    privileged:\s*true\s*$", proxy)
    assert re.search(r"(?m)^    read_only:\s*true\s*$", proxy)
    assert re.search(r"(?m)^      - ALL\s*$", proxy)
    assert "/var/run/docker.sock:ro" in proxy
    assert "-p /tmp/haproxy.pid" in proxy
    assert "-e '/server-state-file/d'" in proxy
    for key, value in {
        "POST": '"0"',
        "CONTAINERS": '"1"',
        "NETWORKS": '"1"',
        "EVENTS": '"1"',
        "INFO": '"1"',
    }.items():
        assert re.search(rf"(?m)^      {key}: {re.escape(value)}\s*$", proxy)
    for denied in ("EXEC", "IMAGES", "VOLUMES", "SECRETS", "AUTH"):
        assert re.search(rf"(?m)^      {denied}: \"0\"\s*$", proxy)
    assert re.search(
        r"(?ms)^  docker_api:\s*\n    driver: bridge\s*\n    internal: true",
        source,
    )


def test_application_images_run_as_non_root_and_traefik_uses_high_port():
    for repository, dockerfile in (
        ("pdfapigateway", "Dockerfile"),
        ("pdfcrudservice", "Dockerfile"),
        ("pdfextractext", "Dockerfile"),
    ):
        source = (ROOT.parent / repository / dockerfile).read_text(encoding="utf-8")
        assert "USER 10001:10001" in source
        assert "ENV UV_CACHE_DIR=/tmp/uv-cache" in source

    source = COMPOSE.read_text(encoding="utf-8")
    public = _service_block(source, "traefik-public")
    internal = _service_block(source, "traefik-internal")
    assert re.search(r'(?m)^    user:\s*"65532:65532"\s*$', public)
    assert re.search(r'(?m)^    user:\s*"65532:65532"\s*$', internal)
    assert "--entrypoints.web.address=:8080" in public
    assert "127.0.0.1:${TRAEFIK_PUBLIC_HOST_PORT:-8080}:8080" in public
