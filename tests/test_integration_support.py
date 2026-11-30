"""Pruebas locales para las utilidades reutilizables de integración."""

import hashlib
from pathlib import Path

import httpx
import pytest

from tests.integration_support import (
    ChecksumRegistry,
    ReadinessTimeout,
    make_corrupt_pdf,
    make_empty_upload,
    make_invalid_mime_upload,
    make_oversized_pdf,
    make_valid_pdf,
    new_scenario_id,
    sha256_hex,
    wait_until,
)
from tests.http_test_config import HttpTestConfig


@pytest.mark.local
@pytest.mark.security
def test_valid_pdf_is_reproducible_and_differs_by_identifier():
    first = make_valid_pdf("scenario-a")
    repeat = make_valid_pdf("scenario-a")
    other = make_valid_pdf("scenario-b")

    assert first.startswith(b"%PDF-1.4")
    assert first == repeat
    assert first != other
    assert sha256_hex(first) != sha256_hex(other)


@pytest.mark.local
@pytest.mark.security
def test_pdf_has_valid_xref_and_eof_markers():
    pdf = make_valid_pdf("validity-check")

    assert b"xref\n" in pdf
    assert b"trailer\n" in pdf
    assert pdf.rstrip().endswith(b"%%EOF")


@pytest.mark.local
@pytest.mark.security
def test_checksum_uses_sha256():
    content = b"known checksum input"

    assert sha256_hex(content) == hashlib.sha256(content).hexdigest()


@pytest.mark.local
@pytest.mark.security
def test_invalid_upload_cases_keep_bytes_filename_and_mime_separate():
    wrong_mime = make_invalid_mime_upload("mime-case")
    empty = make_empty_upload("empty-case")
    corrupt = make_corrupt_pdf("corrupt-case")

    assert wrong_mime.content.startswith(b"%PDF-1.4")
    assert wrong_mime.filename.endswith(".pdf")
    assert wrong_mime.content_type == "text/plain"
    assert empty.content == b""
    assert empty.content_type == "application/pdf"
    assert corrupt.content.startswith(b"%PDF-")
    assert corrupt.content_type == "application/pdf"
    assert b"xref\n" not in corrupt.content
    assert b"not a PDF object graph" in corrupt.content


@pytest.mark.local
@pytest.mark.security
def test_upload_factory_fixture_exposes_independent_multipart_properties(
    scenario_id, pdf_bytes_factory, invalid_upload_factory
):
    pdf = pdf_bytes_factory(scenario_id)
    invalid_mime = invalid_upload_factory["invalid_mime"](scenario_id)
    oversized = invalid_upload_factory["oversized"](scenario_id)

    assert pdf == invalid_mime.content
    assert invalid_mime.filename.endswith(".pdf")
    assert invalid_mime.content_type == "text/plain"
    assert len(oversized.content) > 5 * 1024 * 1024


@pytest.mark.local
@pytest.mark.security
def test_oversized_pdf_exceeds_configured_five_mib_limit():
    upload = make_oversized_pdf("large-case")

    assert upload.content.startswith(b"%PDF-1.4")
    assert len(upload.content) == 5 * 1024 * 1024 + 1
    assert upload.content_type == "application/pdf"


@pytest.mark.local
@pytest.mark.security
def test_scenario_ids_are_unique():
    assert new_scenario_id() != new_scenario_id()


@pytest.mark.local
@pytest.mark.security
def test_checksum_registry_records_before_any_request_and_is_instance_local(
    checksum_registry: ChecksumRegistry,
):
    content = make_valid_pdf("register-first")
    checksum = checksum_registry.register("scenario-1", content)

    assert checksum == sha256_hex(content)
    assert checksum_registry.checksums == frozenset({checksum})
    assert ChecksumRegistry().checksums == frozenset()
    assert checksum_registry.register("scenario-1", content) == checksum


@pytest.mark.local
@pytest.mark.security
def test_checksum_registry_rejects_same_scenario_with_different_content():
    registry = ChecksumRegistry()
    registry.register("scenario-1", b"first")

    with pytest.raises(ValueError, match="scenario"):
        registry.register("scenario-1", b"second")


@pytest.mark.local
@pytest.mark.security
def test_checksum_is_registered_before_mocked_post(
    checksum_registry, mock_http_client_factory
):
    payload = make_valid_pdf("register-before-post")
    scenario = "post-scenario"
    checksum = checksum_registry.register(scenario, payload)
    observations: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observations.append(checksum in checksum_registry.checksums)
        return httpx.Response(202, request=request)

    config = HttpTestConfig(
        base_url="http://127.0.0.1:18080",
        compose_project="pdf-http-test",
        database="pdf_database_test",
        compose_file=Path("mock-compose"),
    )
    with mock_http_client_factory(config, handler) as client:
        response = client.post(
            "/documents/",
            files={"file": ("same.pdf", payload, "application/pdf")},
        )

    assert response.status_code == 202
    assert observations == [True]


@pytest.mark.local
@pytest.mark.security
def test_http_client_uses_mock_transport_and_closes_without_retries(
    mock_http_client_factory,
):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(202, json={"ticket": "local"}, request=request)

    config = HttpTestConfig(
        base_url="http://127.0.0.1:18080",
        compose_project="pdf-http-test",
        database="pdf_database_test",
        compose_file=Path("mock-compose"),
    )
    client = mock_http_client_factory(config, handler)
    timeout = client.timeout

    assert timeout.connect == 3
    assert timeout.read == 10
    assert timeout.write == 10
    assert timeout.pool == 3
    assert client.trust_env is False
    assert client.follow_redirects is False

    with client:
        response = client.post(
            "/documents/",
            files={"file": ("same.pdf", make_valid_pdf("same"), "application/pdf")},
        )

    assert response.status_code == 202
    assert response.json() == {"ticket": "local"}
    assert len(requests) == 1
    assert client.is_closed


@pytest.mark.local
@pytest.mark.security
def test_http_client_preserves_redirect_response(mock_http_client_factory):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            307,
            headers={"Location": "/other"},
            request=request,
        )

    config = HttpTestConfig(
        base_url="http://127.0.0.1:18080",
        compose_project="pdf-http-test",
        database="pdf_database_test",
        compose_file=Path("mock-compose"),
    )
    with mock_http_client_factory(config, handler) as client:
        response = client.post("/documents/", content=b"payload")

    assert response.status_code == 307
    assert response.headers["location"] == "/other"


@pytest.mark.local
@pytest.mark.security
def test_http_client_does_not_retry_failed_post(mock_http_client_factory):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise httpx.ConnectError("simulated transport failure", request=request)

    config = HttpTestConfig(
        base_url="http://127.0.0.1:18080",
        compose_project="pdf-http-test",
        database="pdf_database_test",
        compose_file=Path("mock-compose"),
    )
    with mock_http_client_factory(config, handler) as client:
        with pytest.raises(httpx.ConnectError):
            client.post("/documents/", content=b"payload")

    assert len(requests) == 1


@pytest.mark.local
@pytest.mark.security
def test_wait_until_returns_immediately_when_condition_is_true():
    sleeps: list[float] = []

    assert wait_until(
        lambda: True,
        timeout=5,
        interval=1,
        monotonic=lambda: 10,
        sleep=sleeps.append,
    )
    assert sleeps == []


@pytest.mark.local
@pytest.mark.security
def test_wait_until_polls_until_condition_becomes_true():
    now = [0.0]
    sleeps: list[float] = []
    states = iter([False, False, True])

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    assert wait_until(
        lambda: next(states),
        timeout=5,
        interval=1,
        monotonic=lambda: now[0],
        sleep=sleep,
    )
    assert sleeps == [1, 1]


@pytest.mark.local
@pytest.mark.security
def test_wait_until_recovers_from_transient_predicate_errors():
    now = [0.0]
    attempts = [0]

    def predicate() -> bool:
        attempts[0] += 1
        if attempts[0] == 1:
            raise OSError("credential=must-not-appear")
        return True

    def sleep(seconds: float) -> None:
        now[0] += seconds

    assert wait_until(
        predicate,
        timeout=3,
        interval=0.5,
        retry_exceptions=(OSError,),
        monotonic=lambda: now[0],
        sleep=sleep,
    )
    assert attempts[0] == 2


@pytest.mark.local
@pytest.mark.security
def test_wait_until_propagates_unexpected_programming_errors():
    with pytest.raises(AssertionError, match="unexpected"):
        wait_until(
            lambda: (_ for _ in ()).throw(AssertionError("unexpected")),
            timeout=2,
            interval=0.5,
            retry_exceptions=(OSError,),
            monotonic=lambda: 0,
            sleep=lambda _: None,
        )


@pytest.mark.local
@pytest.mark.security
def test_wait_until_rejects_success_returned_after_deadline():
    now = [0.0]
    calls = [0]

    def predicate() -> bool:
        calls[0] += 1
        now[0] = 2.0
        return True

    with pytest.raises(ReadinessTimeout):
        wait_until(
            predicate,
            timeout=1,
            interval=0.25,
            monotonic=lambda: now[0],
            sleep=lambda _: pytest.fail("no sleep after deadline"),
        )

    assert calls[0] == 1


@pytest.mark.local
@pytest.mark.security
def test_wait_until_does_not_call_predicate_again_after_deadline():
    now = [0.0]
    calls = [0]

    def predicate() -> bool:
        calls[0] += 1
        now[0] += 0.45
        return False

    def sleep(seconds: float) -> None:
        now[0] += seconds

    with pytest.raises(ReadinessTimeout):
        wait_until(
            predicate,
            timeout=1,
            interval=0.45,
            monotonic=lambda: now[0],
            sleep=sleep,
        )

    assert calls[0] == 2


@pytest.mark.local
@pytest.mark.security
def test_wait_until_timeout_has_safe_diagnostic():
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    with pytest.raises(ReadinessTimeout) as error:
        wait_until(
            lambda: (_ for _ in ()).throw(
                OSError("mongodb://user:secret@host")
            ),
            timeout=1,
            interval=0.4,
            retry_exceptions=(OSError,),
            monotonic=lambda: now[0],
            sleep=sleep,
        )

    assert "readiness" in str(error.value)
    assert "OSError" in str(error.value)
    assert "secret" not in str(error.value)
    assert "mongodb://" not in str(error.value)
