"""Datos y utilidades locales reutilizables por la suite de integración.

No se crean clientes hacia servicios reales en este módulo. El único cliente
disponible aquí exige un HTTPX MockTransport.
"""

from dataclasses import dataclass
import hashlib
import time
from typing import Callable
from uuid import uuid4

import httpx

from tests.http_test_config import HttpTestConfig


MAX_UPLOAD_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class UploadPayload:
    """Partes independientes de un archivo multipart."""

    content: bytes
    filename: str
    content_type: str


def new_scenario_id() -> str:
    """Identificador único adecuado para nombres y contenido de fixtures."""
    return uuid4().hex


def _pdf_bytes(identifier: str, *, padding: int = 0) -> bytes:
    if not identifier:
        raise ValueError("El identificador del PDF no puede estar vacío")

    # Codificar el texto como literal hexadecimal evita escapes PDF variables
    # y hace que identificadores UTF-8 sean deterministas.
    text = identifier.encode("utf-8").hex().encode("ascii")
    stream = (
        b"BT /F1 10 Tf 72 720 Td <"
        + text
        + b"> Tj ET"
        + (b" " * padding)
        + b"\n"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ),
        (
            b"<< /Length "
            + str(len(stream)).encode("ascii")
            + b" >>\nstream\n"
            + stream
            + b"endstream"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]

    result = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(result))
        result.extend(f"{index} 0 obj\n".encode("ascii"))
        result.extend(body)
        result.extend(b"\nendobj\n")

    xref_offset = len(result)
    result.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    result.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        result.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    result.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(result)


def make_valid_pdf(identifier: str) -> bytes:
    """Genera un PDF de una página, reproducible y válido, completamente en memoria."""
    return _pdf_bytes(identifier)


def make_invalid_mime_upload(identifier: str) -> UploadPayload:
    """PDF válido enviado con MIME que no corresponde."""
    return UploadPayload(
        content=make_valid_pdf(identifier),
        filename=f"{identifier}.pdf",
        content_type="text/plain",
    )


def make_empty_upload(identifier: str) -> UploadPayload:
    return UploadPayload(
        content=b"",
        filename=f"{identifier}.pdf",
        content_type="application/pdf",
    )


def make_corrupt_pdf(identifier: str) -> UploadPayload:
    return UploadPayload(
        content=(
            b"%PDF-1.4\n"
            + f"% scenario {identifier}\n".encode("utf-8")
            + b"not a PDF object graph\x00\xff\n%%EOF\n"
        ),
        filename=f"{identifier}.pdf",
        content_type="application/pdf",
    )


def make_oversized_pdf(
    identifier: str, *, limit_bytes: int = MAX_UPLOAD_BYTES
) -> UploadPayload:
    """PDF válido cuyo stream relleno supera el límite sin crear archivo físico."""
    if limit_bytes < 1:
        raise ValueError("El límite debe ser positivo")
    base_size = len(_pdf_bytes(identifier))
    target_size = max(base_size, limit_bytes + 1)
    padding = max(0, target_size - base_size)
    content = _pdf_bytes(identifier, padding=padding)
    # El campo /Length también crece al cambiar la cantidad de relleno.
    for _ in range(4):
        difference = target_size - len(content)
        if difference == 0:
            break
        padding += difference
        content = _pdf_bytes(identifier, padding=padding)
    # El relleno vive dentro del stream, por lo que el documento sigue siendo
    # estructuralmente un PDF y su tamaño es exactamente límite + 1.
    if len(content) != target_size:
        raise AssertionError("No se pudo construir el PDF de tamaño esperado")
    return UploadPayload(
        content=content,
        filename=f"{identifier}.pdf",
        content_type="application/pdf",
    )


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class ChecksumRegistry:
    """Registro por instancia de checksums propios de una ejecución/escenario."""

    def __init__(self) -> None:
        self._checksums_by_scenario: dict[str, str] = {}

    def register(self, scenario_id: str, content: bytes) -> str:
        if not scenario_id:
            raise ValueError("El identificador de escenario no puede estar vacío")
        checksum = sha256_hex(content)
        previous = self._checksums_by_scenario.get(scenario_id)
        if previous is not None and previous != checksum:
            raise ValueError(
                "Un escenario no puede registrar contenido distinto"
            )
        self._checksums_by_scenario[scenario_id] = checksum
        return checksum

    @property
    def checksums(self) -> frozenset[str]:
        return frozenset(self._checksums_by_scenario.values())

    @property
    def checksums_by_scenario(self) -> dict[str, str]:
        return dict(self._checksums_by_scenario)


HTTP_TIMEOUT = httpx.Timeout(connect=3.0, read=10.0, write=10.0, pool=3.0)


def create_mock_http_client(
    config: HttpTestConfig,
    handler: Callable[[httpx.Request], httpx.Response],
) -> httpx.Client:
    """Construye un cliente HTTPX local; no admite transportes de red reales."""
    if config.base_url != "http://127.0.0.1:18080":
        raise ValueError("La configuración no apunta al destino HTTP TEST")
    if config.compose_project != "pdf-http-test":
        raise ValueError("La configuración no identifica el proyecto HTTP TEST")
    if config.database != "pdf_database_test":
        raise ValueError("La configuración no identifica la base HTTP TEST")

    return httpx.Client(
        base_url=config.base_url,
        transport=httpx.MockTransport(handler),
        timeout=HTTP_TIMEOUT,
        trust_env=False,
        follow_redirects=False,
    )


class ReadinessTimeout(TimeoutError):
    """Timeout de polling sin incluir mensajes posiblemente sensibles."""

    def __init__(
        self,
        timeout: float,
        last_error_type: str | None,
    ) -> None:
        self.timeout = timeout
        self.last_error_type = last_error_type
        detail = (
            f"; último error transitorio: {last_error_type}"
            if last_error_type
            else ""
        )
        super().__init__(
            f"Timeout esperando la condición de readiness tras "
            f"{timeout:g}s{detail}"
        )


def wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float,
    interval: float,
    retry_exceptions: tuple[type[Exception], ...] = (),
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Espera hasta un deadline monotónico y reintenta solo errores autorizados.

    La comprobación inicial es inmediata. Este polling no puede interrumpir un
    predicado bloqueante: sus operaciones deben usar timeouts propios acotados.
    """
    if timeout < 0:
        raise ValueError("El timeout no puede ser negativo")
    if interval <= 0:
        raise ValueError("El intervalo debe ser positivo")

    deadline = monotonic() + timeout
    last_error_type: str | None = None
    first_attempt = True
    while True:
        before_attempt = monotonic()
        if not first_attempt and before_attempt >= deadline:
            raise ReadinessTimeout(timeout, last_error_type)
        first_attempt = False

        succeeded = False
        try:
            succeeded = predicate()
            last_error_type = None
        except Exception as exc:
            if not isinstance(exc, retry_exceptions):
                raise
            # Guardar solo el tipo, nunca el mensaje que podría contener secretos.
            last_error_type = type(exc).__name__

        after_attempt = monotonic()
        if succeeded and after_attempt <= deadline:
            return True
        if after_attempt >= deadline:
            raise ReadinessTimeout(timeout, last_error_type)
        sleep(min(interval, deadline - after_attempt))
