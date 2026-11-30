"""Acceso explícito y acotado al entorno HTTP TEST para integración."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import json
import os
import re
import subprocess
import warnings
from typing import Any, Iterator, Mapping, Sequence

import httpx

from tests.http_test_config import (
    EXPECTED_BASE_URL,
    EXPECTED_COMPOSE_PROJECT,
    EXPECTED_DATABASE,
    HttpTestConfig,
    load_http_test_config,
)
from tests.integration_support import (
    ChecksumRegistry,
    UploadPayload,
    wait_until,
)
from tests.runtime_validation import (
    COMMAND_TIMEOUT_SECONDS,
    MONGO_COMMAND_TIMEOUT_SECONDS,
    RuntimeValidationError,
    collect_docker_snapshot,
    docker_command,
    run_read_only_command,
    validate_runtime_environment,
    _run_docker,
)


REAL_HTTP_TIMEOUT = httpx.Timeout(connect=3.0, read=15.0, write=15.0, pool=3.0)
MONGO_ACTION_TIMEOUT_SECONDS = MONGO_COMMAND_TIMEOUT_SECONDS + 5
_CHECKSUM = re.compile(r"^[0-9a-f]{64}$")
_DOCUMENT_ID = re.compile(r"^[0-9a-fA-F]{24}$")


def create_real_http_client(
    config: HttpTestConfig,
    *,
    runtime_validator=validate_runtime_environment,
) -> httpx.Client:
    """Autoriza y valida TEST antes de abrir el cliente con transporte real."""
    if os.environ.get("PDF_HTTP_TESTS") != "1":
        raise RuntimeValidationError(
            "El cliente HTTP real requiere PDF_HTTP_TESTS=1"
        )

    approved_config = load_http_test_config()
    if config != approved_config or config.base_url != EXPECTED_BASE_URL:
        raise RuntimeValidationError(
            "El cliente HTTP solo admite la configuración TEST aprobada"
        )
    if (
        config.compose_project != EXPECTED_COMPOSE_PROJECT
        or config.database != EXPECTED_DATABASE
    ):
        raise RuntimeValidationError(
            "El cliente HTTP solo admite el proyecto y la base TEST"
        )

    runtime_validator(config)
    return httpx.Client(
        base_url=EXPECTED_BASE_URL,
        timeout=REAL_HTTP_TIMEOUT,
        transport=httpx.HTTPTransport(retries=0),
        trust_env=False,
        follow_redirects=False,
    )


_MONGO_DATA_SCRIPT = r'''
import base64
import ipaddress
import json
import socket
import sys

from bson import ObjectId
from gridfs import GridFSBucket
from pymongo import MongoClient
from pymongo.uri_parser import parse_uri
from src.config.config import settings


def _identity(expected_ip):
    parsed = parse_uri(settings.mongo_url)
    options = {key.lower(): value for key, value in parsed["options"].items()}
    hosts = parsed["nodelist"]
    username = parsed.get("username") or ""
    auth_database = options.get("authsource", parsed.get("database") or "")
    if (
        settings.mongo_db_dev != "pdf_database_test"
        or parsed.get("database") != "pdf_database_test"
        or username != "pdf_ms3_test"
        or auth_database != "pdf_database_test"
        or len(hosts) != 1
        or hosts[0][0].lower() != "db"
        or hosts[0][1] != 27017
        or set(options) - {"authsource"}
    ):
        raise ValueError

    target = ipaddress.ip_address(expected_ip)
    resolved = {
        ipaddress.ip_address(record[4][0])
        for record in socket.getaddrinfo("db", 27017, type=socket.SOCK_STREAM)
    }
    if resolved != {target}:
        raise ValueError

    client = MongoClient(
        host=str(target),
        port=27017,
        username=username,
        password=parsed.get("password"),
        authSource=auth_database,
        directConnection=True,
        serverSelectionTimeoutMS=4000,
        connectTimeoutMS=3000,
        socketTimeoutMS=5000,
        retryReads=False,
    )
    client.admin.command("ping")
    auth_info = client.admin.command("connectionStatus").get("authInfo", {})
    users = {
        (entry.get("user"), entry.get("db"))
        for entry in auth_info.get("authenticatedUsers", [])
    }
    address = client.address
    if (
        ("pdf_ms3_test", "pdf_database_test") not in users
        or ipaddress.ip_address(address[0]) != target
        or address[1] != 27017
    ):
        client.close()
        raise ValueError
    return client, parsed, username, auth_database


def _public_document(document):
    return {
        "id": str(document["_id"]),
        "filename": document.get("filename"),
        "checksum": document.get("checksum"),
        "size_bytes": document.get("size_bytes"),
        "status": document.get("status"),
        "file_id": str(document["file_id"]) if document.get("file_id") else None,
    }


try:
    expected_ip, action, raw_payload = sys.argv[1:4]
    payload = json.loads(raw_payload)
    checksums = payload.get("checksums", [])
    if any(
        not isinstance(value, str)
        or len(value) != 64
        or any(char not in "0123456789abcdef" for char in value)
        for value in checksums
    ):
        raise ValueError

    client, parsed, username, auth_database = _identity(expected_ip)
    try:
        database = client["pdf_database_test"]
        documents = database[settings.mongo_collection]
        files = database["fs.files"]
        bucket = GridFSBucket(database)
        result = {"ok": True}

        if action == "inspect":
            document_ids = payload.get("document_ids", [])
            if any(
                not isinstance(value, str)
                or len(value) != 24
                or any(char not in "0123456789abcdefABCDEF" for char in value)
                for value in document_ids
            ):
                raise ValueError
            terms = []
            if checksums:
                terms.append({"checksum": {"$in": checksums}})
            if document_ids:
                terms.append(
                    {"_id": {"$in": [ObjectId(value) for value in document_ids]}}
                )
            found_documents = (
                list(documents.find({"$or": terms})) if terms else []
            )
            found_files = (
                list(files.find({"metadata.checksum": {"$in": checksums}}))
                if checksums
                else []
            )
            read_checksum = payload.get("read_checksum")
            read_data = None
            consistent = None
            if read_checksum:
                matches = [
                    document
                    for document in found_documents
                    if document.get("checksum") == read_checksum
                ]
                if len(matches) == 1:
                    document = matches[0]
                    file_id = document.get("file_id")
                    file_document = next(
                        (
                            item
                            for item in found_files
                            if item.get("_id") == file_id
                        ),
                        None,
                    )
                    metadata = (
                        file_document.get("metadata") or {}
                        if file_document
                        else {}
                    )
                    consistent = bool(
                        file_document
                        and file_document.get("filename")
                        == document.get("filename")
                        and file_document.get("length")
                        == document.get("size_bytes")
                        and metadata.get("checksum") == read_checksum
                        and metadata.get("document_id") == str(document["_id"])
                        and metadata.get("upload_owner_id")
                        and metadata.get("upload_fencing_token")
                    )
                    if consistent:
                        content = bucket.open_download_stream(file_id).read()
                        read_data = base64.b64encode(content).decode("ascii")
            result.update(
                documents=[_public_document(item) for item in found_documents],
                files=[
                    {
                        "id": str(item["_id"]),
                        "filename": item.get("filename"),
                        "length": item.get("length"),
                        "checksum": (item.get("metadata") or {}).get("checksum"),
                        "document_id": (item.get("metadata") or {}).get("document_id"),
                        "has_upload_owner": bool(
                            (item.get("metadata") or {}).get("upload_owner_id")
                        ),
                        "has_fencing_token": bool(
                            (item.get("metadata") or {}).get("upload_fencing_token")
                        ),
                    }
                    for item in found_files
                ],
                content_base64=read_data,
                content_metadata_consistent=consistent,
            )
        elif action == "cleanup":
            cleaned = []
            for candidate in payload.get("owned", []):
                checksum = candidate.get("checksum")
                document_id = candidate.get("document_id")
                filename = candidate.get("filename")
                if (
                    checksum not in checksums
                    or not isinstance(document_id, str)
                    or len(document_id) != 24
                    or not isinstance(filename, str)
                ):
                    raise ValueError
                object_id = ObjectId(document_id)
                document = documents.find_one(
                    {
                        "_id": object_id,
                        "checksum": checksum,
                        "filename": filename,
                    }
                )
                if not document:
                    continue
                if document.get("status") != "pending":
                    continue
                file_id = document.get("file_id")
                if not isinstance(file_id, ObjectId):
                    continue
                file_document = files.find_one(
                    {
                        "_id": file_id,
                        "filename": filename,
                        "length": document.get("size_bytes"),
                        "metadata.checksum": checksum,
                        "metadata.document_id": document_id,
                    }
                )
                metadata = (file_document or {}).get("metadata") or {}
                if not (
                    file_document
                    and metadata.get("upload_owner_id")
                    and metadata.get("upload_fencing_token")
                ):
                    continue
                bucket.delete(file_id)
                deleted = documents.delete_one(
                    {
                        "_id": object_id,
                        "checksum": checksum,
                        "filename": filename,
                        "status": "pending",
                        "file_id": file_id,
                    }
                )
                if deleted.deleted_count == 1:
                    cleaned.append(document_id)

            remaining_documents = (
                list(documents.find({"checksum": {"$in": checksums}}))
                if checksums
                else []
            )
            remaining_files = (
                list(files.find({"metadata.checksum": {"$in": checksums}}))
                if checksums
                else []
            )
            result.update(
                cleaned_document_ids=cleaned,
                pending=[
                    {
                        "checksum": document.get("checksum"),
                        "document_id": str(document["_id"]),
                        "status": document.get("status"),
                    }
                    for document in remaining_documents
                ]
                + [
                    {
                        "checksum": (item.get("metadata") or {}).get("checksum"),
                        "file_id": str(item["_id"]),
                        "filename": item.get("filename"),
                    }
                    for item in remaining_files
                ],
            )
        else:
            raise ValueError
        print(json.dumps(result))
    finally:
        client.close()
except Exception:
    print('{"ok": false}')
    sys.exit(2)
'''


class MongoTestOperationError(RuntimeError):
    """Fallo genérico, sin salida de proceso ni URI de MongoDB."""


def _is_ip_address(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def run_mongo_test_action(
    container_id: str,
    database_ip: str,
    action: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Ejecuta una operación acotada y revalida Mongo TEST dentro de MS3."""
    if (
        not re.fullmatch(r"[0-9a-f]{64}", container_id)
        or not _is_ip_address(database_ip)
        or action not in {"inspect", "cleanup"}
    ):
        raise MongoTestOperationError("Destino u operación Mongo TEST no válidos")
    arguments = [
        "docker",
        "exec",
        container_id,
        "uv",
        "run",
        "--no-sync",
        "python",
        "-c",
        _MONGO_DATA_SCRIPT,
        database_ip,
        action,
        json.dumps(payload, separators=(",", ":")),
    ]
    try:
        completed = subprocess.run(
            docker_command(arguments),
            capture_output=True,
            text=True,
            timeout=MONGO_ACTION_TIMEOUT_SECONDS,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise MongoTestOperationError(
            "La operación Mongo TEST no pudo completarse"
        ) from None
    if completed.returncode != 0:
        raise MongoTestOperationError(
            "La operación Mongo TEST no pudo completarse"
        )
    try:
        result = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError):
        raise MongoTestOperationError(
            "La respuesta Mongo TEST no tiene formato válido"
        ) from None
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise MongoTestOperationError(
            "La operación Mongo TEST fue rechazada"
        )
    return result


@dataclass
class MongoTestStore:
    container_id: str
    database_ip: str

    def inspect(
        self,
        checksums: Sequence[str],
        *,
        document_ids: Sequence[str] = (),
        read_checksum: str | None = None,
    ) -> dict[str, Any]:
        return run_mongo_test_action(
            self.container_id,
            self.database_ip,
            "inspect",
            {
                "checksums": list(checksums),
                "document_ids": list(document_ids),
                "read_checksum": read_checksum,
            },
        )

    def cleanup(
        self,
        checksums: Sequence[str],
        owned: Sequence[Mapping[str, str]],
    ) -> dict[str, Any]:
        return run_mongo_test_action(
            self.container_id,
            self.database_ip,
            "cleanup",
            {"checksums": list(checksums), "owned": list(owned)},
        )


class OwnedUploadScope:
    """Registra solo checksums propios y IDs confirmados por respuestas 202."""

    def __init__(self, store: MongoTestStore) -> None:
        self.store = store
        self.registry = ChecksumRegistry()
        self._candidates: dict[str, dict[str, str]] = {}
        self._owned: dict[str, dict[str, str]] = {}

    def prepare(self, scenario_id: str, payload: UploadPayload) -> str:
        checksum = self.registry.register(scenario_id, payload.content)
        state = self.store.inspect([checksum])
        if state["documents"] or state["files"]:
            raise RuntimeError(
                "El checksum de prueba ya existe; se omite la solicitud HTTP"
            )
        self._candidates[checksum] = {
            "scenario_id": scenario_id,
            "filename": payload.filename,
        }
        return checksum

    def register_replay(self, scenario_id: str, payload: UploadPayload) -> str:
        checksum = self.registry.register(scenario_id, payload.content)
        if checksum not in self._candidates:
            raise RuntimeError("El checksum repetido no pertenece a este escenario")
        return checksum

    def record_accepted(
        self, checksum: str, response_status: int, document_id: str
    ) -> None:
        if (
            response_status == 202
            and checksum in self._candidates
            and _DOCUMENT_ID.fullmatch(document_id)
        ):
            self._owned[checksum] = {
                "checksum": checksum,
                "document_id": document_id,
                "filename": self._candidates[checksum]["filename"],
            }

    def cleanup(self) -> dict[str, Any]:
        return self.store.cleanup(
            sorted(self.registry.checksums),
            list(self._owned.values()),
        )


def _warn_pending(resources: Sequence[Mapping[str, Any]]) -> None:
    if resources:
        warnings.warn(
            "Quedaron recursos HTTP TEST sin eliminar por no poder confirmar "
            f"su propiedad/estado: {list(resources)!r}",
            RuntimeWarning,
            stacklevel=2,
        )


def wait_for_ms3_readiness(container_id: str) -> None:
    """Espera el /ready local de MS3, ejecutado dentro del contenedor validado."""
    def ready() -> bool:
        try:
            output = _run_docker(
                run_read_only_command,
                [
                    "docker",
                    "exec",
                    container_id,
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-c",
                    (
                        "import urllib.request; "
                        "r=urllib.request.urlopen("
                        "'http://127.0.0.1:8000/ready', timeout=4); "
                        "print(r.status)"
                    ),
                ],
                COMMAND_TIMEOUT_SECONDS,
            )
        except RuntimeValidationError:
            return False
        return output.strip() == "200"

    wait_until(ready, timeout=30, interval=1)


def wait_for_gateway_readiness(client: httpx.Client) -> None:
    """Exige el health check del Gateway TEST sin seguir redirecciones."""
    def ready() -> bool:
        try:
            return client.get("/health").status_code == 200
        except httpx.RequestError:
            return False

    wait_until(
        ready,
        timeout=20,
        interval=0.5,
        retry_exceptions=(httpx.RequestError,),
    )


def integration_context(config: HttpTestConfig) -> Iterator[dict[str, Any]]:
    """Precondición común: runtime validado, readiness y cliente real cerrado."""
    client = None
    try:
        client = create_real_http_client(config)
        snapshot = collect_docker_snapshot(config)
        services = {
            container.labels["com.docker.compose.service"]: container
            for container in snapshot.containers
        }
        wait_for_ms3_readiness(services["crud-service"].container_id)
        wait_for_gateway_readiness(client)
        yield {
            "config": config,
            "client": client,
            "store": MongoTestStore(
                services["crud-service"].container_id,
                services["db"].networks[
                    f"{EXPECTED_COMPOSE_PROJECT}_db_net"
                ].ip_address,
            ),
        }
    finally:
        if client is not None:
            client.close()
