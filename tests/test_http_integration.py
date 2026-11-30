"""Flujos HTTP esenciales contra el Gateway Compose HTTP TEST."""

import base64
from datetime import datetime

import pytest

from tests.integration_support import UploadPayload, make_valid_pdf, sha256_hex


pytestmark = pytest.mark.integration_http


def _upload(client, payload, filename=None):
    upload_name = filename or payload.filename
    return client.post(
        "/documents/",
        files={
            "file": (
                upload_name,
                payload.content,
                payload.content_type,
            )
        },
    )


def test_receive_idempotency_persistence_queries_and_public_restrictions(
    http_test_context, owned_uploads, scenario_id
):
    client = http_test_context["client"]
    store = http_test_context["store"]
    content = make_valid_pdf(scenario_id)
    payload = UploadPayload(
        content=content,
        filename=f"{scenario_id}.pdf",
        content_type="application/pdf",
    )
    checksum = owned_uploads.prepare(scenario_id, payload)
    response = _upload(client, payload)
    body = response.json() if response.status_code == 202 else {}
    owned_uploads.record_accepted(
        checksum,
        response.status_code,
        str(body.get("document_id", "")),
    )

    assert response.status_code == 202
    assert set(body) == {"document_id", "status", "created_at", "status_url"}
    assert body["status"] == "pending"
    assert body["status_url"] == f"/documents/{body['document_id']}"
    assert response.headers["Location"] == body["status_url"]
    assert isinstance(datetime.fromisoformat(body["created_at"]), datetime)

    get_response = client.get(body["status_url"])
    assert get_response.status_code == 200
    public_document = get_response.json()
    assert public_document["id"] == body["document_id"]
    assert public_document["filename"] == payload.filename
    assert public_document["checksum"] == checksum
    assert public_document["size_bytes"] == len(content)
    assert public_document["status"] == "pending"

    owned_uploads.register_replay(scenario_id, payload)
    same_name = _upload(client, payload)
    owned_uploads.register_replay(scenario_id, payload)
    renamed = _upload(client, payload, f"{scenario_id}-renamed.pdf")
    assert same_name.status_code == 200
    assert renamed.status_code == 200
    assert same_name.json()["document_id"] == body["document_id"]
    assert renamed.json()["document_id"] == body["document_id"]

    listing = client.get("/documents")
    assert listing.status_code == 200
    assert any(item["id"] == body["document_id"] for item in listing.json())

    persisted = store.inspect([checksum], read_checksum=checksum)
    assert len(persisted["documents"]) == 1
    assert len(persisted["files"]) == 1
    document = persisted["documents"][0]
    grid_file = persisted["files"][0]
    assert document["id"] == body["document_id"]
    assert document["filename"] == payload.filename
    assert document["checksum"] == checksum == sha256_hex(content)
    assert document["size_bytes"] == len(content)
    assert document["status"] == "pending"
    assert document["file_id"] == grid_file["id"]
    assert grid_file["filename"] == payload.filename
    assert grid_file["length"] == len(content)
    assert grid_file["checksum"] == checksum
    assert grid_file["document_id"] == body["document_id"]
    assert grid_file["has_upload_owner"] is True
    assert grid_file["has_fencing_token"] is True
    assert persisted["content_metadata_consistent"] is True
    assert base64.b64decode(persisted["content_base64"], validate=True) == content

    invalid_id = client.get("/documents/not-an-object-id")
    assert invalid_id.status_code == 400
    absent_id = scenario_id[:24]
    assert store.inspect([], document_ids=[absent_id])["documents"] == []
    missing_id = client.get(f"/documents/{absent_id}")
    assert missing_id.status_code == 404

    before_restricted = store.inspect([checksum])["documents"][0]
    patch_response = client.patch(
        f"/documents/{body['document_id']}",
        json={"status": "failed"},
    )
    delete_response = client.delete(f"/documents/{body['document_id']}")
    assert patch_response.status_code == 405
    assert delete_response.status_code == 405
    assert client.get(body["status_url"]).json() == public_document
    after_restricted = store.inspect([checksum])["documents"][0]
    assert after_restricted == before_restricted

    cleanup = owned_uploads.cleanup()
    assert cleanup["pending"] == []
    assert body["document_id"] in cleanup["cleaned_document_ids"]
    assert store.inspect([checksum])["documents"] == []
    assert store.inspect([checksum])["files"] == []


@pytest.mark.parametrize(
    ("case", "expected_status"),
    [
        ("invalid_mime", 400),
        ("empty", 400),
        ("corrupt", 422),
        ("oversized", 413),
    ],
)
def test_invalid_uploads_are_rejected_without_persistence(
    http_test_context,
    owned_uploads,
    invalid_upload_factory,
    scenario_id,
    case,
    expected_status,
):
    payload = invalid_upload_factory[case](scenario_id)
    checksum = owned_uploads.prepare(scenario_id, payload)

    response = _upload(http_test_context["client"], payload)

    assert response.status_code == expected_status
    persisted = http_test_context["store"].inspect([checksum])
    assert persisted["documents"] == []
    assert persisted["files"] == []
