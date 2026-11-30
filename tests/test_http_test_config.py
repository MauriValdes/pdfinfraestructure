"""Pruebas locales de las salvaguardas del runner HTTP."""

from pathlib import Path

import pytest

from tests.http_test_config import (
    HttpTestConfigurationError,
    load_http_test_config,
    validate_runtime_identity,
)

pytestmark = pytest.mark.local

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


def _workspace(tmp_path: Path, compose: str | None = COMPOSE_CONTENT) -> Path:
    if compose is not None:
        (tmp_path / "docker-compose.http-test.yml").write_text(
            compose, encoding="utf-8"
        )
    return tmp_path


def _environment(**overrides: str) -> dict[str, str]:
    return {
        "PDF_HTTP_TESTS": "1",
        **overrides,
    }


@pytest.mark.security
def test_accepts_only_the_isolated_http_test_target(tmp_path):
    root = _workspace(tmp_path)
    config = load_http_test_config(_environment(), root=root)

    assert config.base_url == "http://127.0.0.1:18080"
    assert config.compose_project == "pdf-http-test"
    assert config.database == "pdf_database_test"
    assert config.compose_file == root / "docker-compose.http-test.yml"


@pytest.mark.security
@pytest.mark.parametrize(
    "base_url",
    [
        "http://127.0.0.1:8080",
        "http://localhost:18080",
        "http://127.0.0.1:27018",
        "https://127.0.0.1:18080",
        "http://user:password@127.0.0.1:18080",
        "http://127.0.0.1:18080/path",
    ],
)
def test_rejects_non_http_test_addresses(tmp_path, base_url: str):
    root = _workspace(tmp_path)
    with pytest.raises(HttpTestConfigurationError):
        load_http_test_config(
            _environment(HTTP_TEST_BASE_URL=base_url), root=root
        )


@pytest.mark.security
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("HTTP_TEST_COMPOSE_PROJECT", "pdf-integration"),
        ("HTTP_TEST_DATABASE", "pdf_database_dev"),
        ("HTTP_TEST_COMPOSE_FILE", "docker-compose.integration.yml"),
        ("HTTP_TEST_COMPOSE_FILE", "..\\other\\docker-compose.http-test.yml"),
    ],
)
def test_rejects_other_compose_projects_databases_and_files(
    tmp_path, key: str, value: str
):
    root = _workspace(tmp_path)
    with pytest.raises(HttpTestConfigurationError):
        load_http_test_config(_environment(**{key: value}), root=root)


@pytest.mark.security
def test_requires_explicit_opt_in(tmp_path):
    root = _workspace(tmp_path)
    with pytest.raises(HttpTestConfigurationError):
        load_http_test_config({}, root=root)


@pytest.mark.security
def test_accepts_default_port_when_env_file_is_absent(tmp_path):
    root = _workspace(tmp_path)

    config = load_http_test_config(_environment(), root=root)

    assert config.base_url == "http://127.0.0.1:18080"


@pytest.mark.security
def test_accepts_correct_port_in_synthetic_env_file(tmp_path):
    root = _workspace(tmp_path)
    (root / ".env").write_text("HTTP_TEST_HOST_PORT=18080\n", encoding="utf-8")

    config = load_http_test_config(_environment(), root=root)

    assert config.base_url == "http://127.0.0.1:18080"


@pytest.mark.security
def test_rejects_incorrect_port_in_synthetic_env_file(tmp_path):
    root = _workspace(tmp_path)
    (root / ".env").write_text("HTTP_TEST_HOST_PORT=8080\n", encoding="utf-8")

    with pytest.raises(HttpTestConfigurationError, match="HTTP_TEST_HOST_PORT"):
        load_http_test_config(_environment(), root=root)


@pytest.mark.security
def test_environment_port_overrides_synthetic_env_file(tmp_path):
    root = _workspace(tmp_path)
    (root / ".env").write_text("HTTP_TEST_HOST_PORT=8080\n", encoding="utf-8")

    config = load_http_test_config(
        _environment(HTTP_TEST_HOST_PORT="18080"), root=root
    )

    assert config.base_url == "http://127.0.0.1:18080"


@pytest.mark.security
@pytest.mark.parametrize("compose", [None, "name: wrong-project\nservices: {}\n"])
def test_rejects_missing_or_incompatible_compose(tmp_path, compose):
    root = _workspace(tmp_path, compose)

    with pytest.raises(HttpTestConfigurationError, match="Compose"):
        load_http_test_config(_environment(), root=root)


@pytest.mark.security
def test_error_messages_do_not_echo_credentials(tmp_path):
    root = _workspace(tmp_path)
    secret_url = "http://user:do-not-print@127.0.0.1:18080"

    with pytest.raises(HttpTestConfigurationError) as error:
        load_http_test_config(
            _environment(HTTP_TEST_BASE_URL=secret_url), root=root
        )

    assert "do-not-print" not in str(error.value)
    assert secret_url not in str(error.value)


@pytest.mark.security
@pytest.mark.parametrize(
    ("project", "services", "database"),
    [
        ("pdf-integration", {"db", "crud-service", "gateway-service"}, "pdf_database_test"),
        ("pdf-http-test", {"db", "crud-service"}, "pdf_database_test"),
        ("pdf-http-test", {"db", "crud-service", "gateway-service"}, "pdf_database_dev"),
    ],
)
def test_rejects_runtime_identity_mismatch(project, services, database):
    with pytest.raises(HttpTestConfigurationError):
        validate_runtime_identity(
            compose_project=project,
            service_names=services,
            database_name=database,
        )


@pytest.mark.security
def test_accepts_runtime_identity_from_read_only_observations():
    validate_runtime_identity(
        compose_project="pdf-http-test",
        service_names={"db", "crud-service", "gateway-service"},
        database_name="pdf_database_test",
    )


@pytest.mark.security
def test_real_compose_static_definition_is_checked_without_reading_real_env(
    monkeypatch,
):
    repo_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("HTTP_TEST_HOST_PORT", "18080")

    config = load_http_test_config(
        {"PDF_HTTP_TESTS": "1", "HTTP_TEST_HOST_PORT": "18080"},
        root=repo_root,
    )

    assert config.compose_file == repo_root / "docker-compose.http-test.yml"
