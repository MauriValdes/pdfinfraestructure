"""Autorización central previa a cualquier fixture de integración."""

import os
import warnings

import pytest

from tests.http_test_config import (
    HttpTestConfigurationError,
    load_http_test_config,
)
from tests.integration_support import (
    ChecksumRegistry,
    create_mock_http_client,
    make_corrupt_pdf,
    make_empty_upload,
    make_invalid_mime_upload,
    make_oversized_pdf,
    make_valid_pdf,
    new_scenario_id,
)
from tests.http_test_runtime import (
    MongoTestOperationError,
    OwnedUploadScope,
    _warn_pending,
    integration_context,
)


@pytest.fixture
def scenario_id() -> str:
    return new_scenario_id()


@pytest.fixture
def pdf_bytes_factory():
    return make_valid_pdf


@pytest.fixture
def invalid_upload_factory():
    return {
        "invalid_mime": make_invalid_mime_upload,
        "empty": make_empty_upload,
        "corrupt": make_corrupt_pdf,
        "oversized": make_oversized_pdf,
    }


@pytest.fixture
def checksum_registry() -> ChecksumRegistry:
    return ChecksumRegistry()


@pytest.fixture
def mock_http_client_factory():
    return create_mock_http_client


@pytest.fixture(scope="session")
def http_test_context():
    """Abre el cliente real solo después de autorización, identidad y readiness."""
    yield from integration_context(load_http_test_config())


@pytest.fixture
def owned_uploads(http_test_context):
    """Limpieza específica de checksums/IDs confirmados por el escenario."""
    scope = OwnedUploadScope(http_test_context["store"])
    yield scope
    try:
        result = scope.cleanup()
    except MongoTestOperationError:
        warnings.warn(
            "La limpieza HTTP TEST no pudo confirmarse; revise los checksums "
            "del escenario antes de retirar recursos manualmente.",
            RuntimeWarning,
            stacklevel=2,
        )
        return
    _warn_pending(result.get("pending", []))


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Bloquea en colección las suites externas que no fueron autorizadas."""
    selected = [
        item
        for item in items
        if item.get_closest_marker("integration_http") is not None
        or item.get_closest_marker("resilience") is not None
    ]
    if not selected:
        return

    if os.environ.get("PDF_HTTP_TESTS") != "1":
        raise pytest.UsageError(
            "Las pruebas integration_http/resilience requieren "
            "PDF_HTTP_TESTS=1; seleccionar un marcador no las autoriza."
        )

    if any(item.get_closest_marker("resilience") for item in selected):
        if os.environ.get("PDF_HTTP_RESILIENCE") != "1":
            raise pytest.UsageError(
                "Las pruebas resilience requieren autorización adicional "
                "PDF_HTTP_RESILIENCE=1."
            )

    try:
        load_http_test_config()
    except (HttpTestConfigurationError, OSError):
        raise pytest.UsageError(
            "La configuración estática HTTP TEST no es válida; "
            "revise el destino, proyecto, puerto, base y Compose."
        ) from None
