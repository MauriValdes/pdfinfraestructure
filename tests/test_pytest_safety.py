"""Pruebas de extremo a extremo del bloqueo central de pytest."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


SOURCE_TESTS = Path(__file__).parent
COMPOSE_CONTENT = """\
name: pdf-http-test
services:
  gateway-service:
    ports:
      - "127.0.0.1:${HTTP_TEST_HOST_PORT:-18080}:8000"
  crud-service:
    environment:
      MONGO_DB_DEV: pdf_database_test
  db: {}
"""
CASE_CONTENT = """\
import os
from pathlib import Path
import pytest

@pytest.fixture
def external_effect(tmp_path):
    Path(os.environ["PYTEST_EXTERNAL_SENTINEL"]).write_text("ran")

def test_local():
    assert True

@pytest.mark.integration_http
def test_http(external_effect):
    assert True

@pytest.mark.resilience
def test_resilience(external_effect):
    assert True
"""


def _sandbox(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    tests = project / "tests"
    tests.mkdir(parents=True)
    conftest_source = SOURCE_TESTS / "conftest.py"
    if conftest_source.is_file():
        shutil.copy2(conftest_source, tests / "conftest.py")
    else:
        (tests / "conftest.py").write_text("", encoding="utf-8")
    shutil.copy2(SOURCE_TESTS / "http_test_config.py", tests / "http_test_config.py")
    shutil.copy2(
        SOURCE_TESTS / "integration_support.py", tests / "integration_support.py"
    )
    shutil.copy2(
        SOURCE_TESTS / "runtime_validation.py", tests / "runtime_validation.py"
    )
    shutil.copy2(
        SOURCE_TESTS / "http_test_runtime.py", tests / "http_test_runtime.py"
    )
    (tests / "__init__.py").write_text("", encoding="utf-8")
    (tests / "test_case.py").write_text(CASE_CONTENT, encoding="utf-8")
    (project / "docker-compose.http-test.yml").write_text(
        COMPOSE_CONTENT, encoding="utf-8"
    )
    (project / "pyproject.toml").write_text(
        """\
[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-ra -m 'not integration_http and not resilience'"
markers = ["integration_http", "resilience"]
""",
        encoding="utf-8",
    )
    return project, tests


def _run(
    project: Path,
    *,
    marker: str | None = None,
    extra_args: tuple[str, ...] = (),
    http_opt_in: str | None = None,
    resilience_opt_in: str | None = None,
    host_port: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for key in ("PDF_HTTP_TESTS", "PDF_HTTP_RESILIENCE", "HTTP_TEST_HOST_PORT"):
        env.pop(key, None)
    if http_opt_in is not None:
        env["PDF_HTTP_TESTS"] = http_opt_in
    if resilience_opt_in is not None:
        env["PDF_HTTP_RESILIENCE"] = resilience_opt_in
    if host_port is not None:
        env["HTTP_TEST_HOST_PORT"] = host_port
    env["PYTEST_EXTERNAL_SENTINEL"] = str(project / "external-fixture-ran")

    command = [sys.executable, "-m", "pytest", "-q", *extra_args]
    if marker is not None:
        command.extend(["-m", marker])
    command.append("tests/test_case.py")
    return subprocess.run(
        command,
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.local
@pytest.mark.security
def test_ordinary_local_pytest_runs_without_opt_in(tmp_path):
    project, _ = _sandbox(tmp_path)

    result = _run(project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


@pytest.mark.local
@pytest.mark.security
@pytest.mark.parametrize(
    ("marker", "http_opt_in", "resilience_opt_in", "expected_message"),
    [
        ("integration_http", None, None, "PDF_HTTP_TESTS=1"),
        ("resilience", None, None, "PDF_HTTP_TESTS=1"),
        ("resilience", "1", None, "PDF_HTTP_RESILIENCE=1"),
    ],
)
def test_pytest_blocks_unapproved_marked_tests_and_their_fixtures(
    tmp_path, marker, http_opt_in, resilience_opt_in, expected_message
):
    project, tests = _sandbox(tmp_path)

    result = _run(
        project,
        marker=marker,
        http_opt_in=http_opt_in,
        resilience_opt_in=resilience_opt_in,
    )

    assert result.returncode != 0
    assert expected_message in result.stdout + result.stderr
    assert not (project / "external-fixture-ran").exists()


@pytest.mark.local
@pytest.mark.security
def test_explicit_marker_and_addopts_override_still_require_opt_in(tmp_path):
    project, tests = _sandbox(tmp_path)

    result = _run(
        project,
        marker="integration_http",
        extra_args=("-o", "addopts="),
    )

    assert result.returncode != 0
    assert "PDF_HTTP_TESTS=1" in result.stdout + result.stderr
    assert not (project / "external-fixture-ran").exists()


@pytest.mark.local
@pytest.mark.security
def test_authorized_http_marker_runs_with_valid_static_configuration(tmp_path):
    project, _ = _sandbox(tmp_path)

    result = _run(
        project,
        marker="integration_http",
        http_opt_in="1",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


@pytest.mark.local
@pytest.mark.security
def test_resilience_requires_and_accepts_both_authorizations(tmp_path):
    project, _ = _sandbox(tmp_path)

    result = _run(
        project,
        marker="resilience",
        http_opt_in="1",
        resilience_opt_in="1",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


@pytest.mark.local
@pytest.mark.security
def test_invalid_static_configuration_blocks_even_with_opt_in(tmp_path):
    project, tests = _sandbox(tmp_path)

    result = _run(
        project,
        marker="integration_http",
        http_opt_in="1",
        host_port="8080",
    )

    assert result.returncode != 0
    assert "configuración estática HTTP TEST" in result.stdout + result.stderr
    assert not (project / "external-fixture-ran").exists()
