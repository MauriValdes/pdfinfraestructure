"""Configuración fail-closed para el runner HTTP TEST.

Este módulo no establece conexiones. La identidad efectiva de los contenedores
deberá comprobarse mediante consultas de solo lectura antes de usarlos.
"""

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit


EXPECTED_BASE_URL = "http://127.0.0.1:18080"
EXPECTED_COMPOSE_PROJECT = "pdf-http-test"
EXPECTED_DATABASE = "pdf_database_test"
EXPECTED_COMPOSE_FILE = "docker-compose.http-test.yml"


class HttpTestConfigurationError(ValueError):
    """Configuración no segura o incompleta para pruebas HTTP TEST."""


@dataclass(frozen=True)
class HttpTestConfig:
    base_url: str
    compose_project: str
    database: str
    compose_file: Path


def validate_runtime_identity(
    *,
    compose_project: str,
    service_names: set[str],
    database_name: str,
) -> None:
    """Valida observaciones de solo lectura recogidas en tiempo de ejecución."""
    expected_services = {"db", "crud-service", "gateway-service"}
    if compose_project != EXPECTED_COMPOSE_PROJECT:
        raise HttpTestConfigurationError(
            "La identidad runtime del proyecto Compose no es HTTP TEST"
        )
    if service_names != expected_services:
        raise HttpTestConfigurationError(
            "Los servicios runtime no coinciden con el entorno HTTP TEST"
        )
    if database_name != EXPECTED_DATABASE:
        raise HttpTestConfigurationError(
            "La base observada en runtime no es pdf_database_test"
        )


def _compose_host_port(env: Mapping[str, str], env_file: Path) -> str:
    """Lee solo HTTP_TEST_HOST_PORT, sin cargar ni mostrar otras variables."""
    if "HTTP_TEST_HOST_PORT" in env:
        return env["HTTP_TEST_HOST_PORT"].strip().strip("\"'")
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() == "HTTP_TEST_HOST_PORT":
                return value.strip().strip("\"'")
    return "18080"


def load_http_test_config(
    environ: Mapping[str, str] | None = None,
    *,
    root: Path | None = None,
) -> HttpTestConfig:
    """Valida la configuración sin imprimir valores ni acceder a servicios."""
    env = os.environ if environ is None else environ
    repo_root = (root or Path(__file__).resolve().parents[1]).resolve()

    if env.get("PDF_HTTP_TESTS") != "1":
        raise HttpTestConfigurationError(
            "Las pruebas HTTP requieren opt-in explícito PDF_HTTP_TESTS=1"
        )

    base_url = env.get("HTTP_TEST_BASE_URL", EXPECTED_BASE_URL)
    try:
        parsed = urlsplit(base_url)
        safe_address = (
            parsed.scheme == "http"
            and parsed.hostname == "127.0.0.1"
            and parsed.port == 18080
            and parsed.username is None
            and parsed.password is None
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        safe_address = False
    if not safe_address:
        raise HttpTestConfigurationError(
            "HTTP_TEST_BASE_URL debe apuntar exactamente a "
            "http://127.0.0.1:18080"
        )

    project = env.get("HTTP_TEST_COMPOSE_PROJECT", EXPECTED_COMPOSE_PROJECT)
    if project != EXPECTED_COMPOSE_PROJECT:
        raise HttpTestConfigurationError(
            "El proyecto Compose debe ser pdf-http-test"
        )

    database = env.get("HTTP_TEST_DATABASE", EXPECTED_DATABASE)
    if database != EXPECTED_DATABASE:
        raise HttpTestConfigurationError(
            "La base HTTP TEST debe ser pdf_database_test"
        )

    compose_file_value = env.get("HTTP_TEST_COMPOSE_FILE", EXPECTED_COMPOSE_FILE)
    if compose_file_value != EXPECTED_COMPOSE_FILE:
        raise HttpTestConfigurationError(
            "Debe utilizarse docker-compose.http-test.yml"
        )
    compose_file = (repo_root / EXPECTED_COMPOSE_FILE).resolve()
    if not compose_file.is_file() or compose_file.parent != repo_root:
        raise HttpTestConfigurationError(
            "No se encontró el Compose HTTP TEST esperado"
        )
    if _compose_host_port(env, repo_root / ".env") != "18080":
        raise HttpTestConfigurationError(
            "HTTP_TEST_HOST_PORT debe ser 18080; no se permiten puertos DEV"
        )

    # Verificación estática adicional. La identidad runtime de contenedores,
    # proyecto y DB se verificará con Docker/Mongo de solo lectura en F.3+.
    compose_text = compose_file.read_text(encoding="utf-8")
    if (
        "name: pdf-http-test" not in compose_text
        or '"127.0.0.1:${HTTP_TEST_HOST_PORT:-18080}:8000"' not in compose_text
        or "MONGO_DB_DEV: pdf_database_test" not in compose_text
    ):
        raise HttpTestConfigurationError(
            "El Compose no coincide con la definición HTTP TEST aprobada"
        )

    return HttpTestConfig(
        base_url=EXPECTED_BASE_URL,
        compose_project=EXPECTED_COMPOSE_PROJECT,
        database=EXPECTED_DATABASE,
        compose_file=compose_file,
    )
