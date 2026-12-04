"""Read-only authenticated probes executed inside the restore network context."""

from __future__ import annotations

import asyncio
import errno
import json
import socket
import sys
from urllib.parse import unquote, urlsplit

import ipaddress

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import OperationFailure


async def denied_by_mongodb(operation) -> bool:
    try:
        await operation
    except OperationFailure as error:
        return error.code == 13
    return False


async def main(source_address: str, context_address: str) -> None:
    source_blocked = False
    try:
        with socket.create_connection((source_address, 27017), timeout=2):
            pass
    except OSError as error:
        source_blocked = error.errno in {
            errno.ECONNREFUSED,
            errno.EHOSTUNREACH,
            errno.ENETUNREACH,
            errno.ETIMEDOUT,
        }

    restore = AsyncIOMotorClient(
        __import__("os").environ["STAGE6_RESTORE_URI"],
        serverSelectionTimeoutMS=4000,
        connectTimeoutMS=2500,
        appname="b5-preflight-restore",
    )
    validation = AsyncIOMotorClient(
        __import__("os").environ["STAGE6_VALIDATION_URI"],
        serverSelectionTimeoutMS=4000,
        connectTimeoutMS=2500,
        appname="b5-preflight-validation",
    )
    inspector = AsyncIOMotorClient(
        __import__("os").environ["STAGE6_INSPECTOR_URI"],
        serverSelectionTimeoutMS=4000,
        connectTimeoutMS=2500,
        appname="b5-preflight-inspector",
    )
    try:
        restore_status = await restore.admin.command(
            {"connectionStatus": 1, "showPrivileges": True}
        )
        validation_status = await validation.admin.command(
            {"connectionStatus": 1, "showPrivileges": True}
        )
        inspector_status = await inspector.admin.command(
            {"connectionStatus": 1, "showPrivileges": True}
        )
        version = await restore.admin.command({"buildInfo": 1})

        restore_db = restore["stage6_restore"]
        restore_collections = await restore_db.list_collection_names()
        validation_db = validation["stage6_restore"]
        read_result = await validation_db["processed_pdfs"].find_one(
            {"_id": "__b5_read_only_probe__"}, projection={"_id": 1}
        )
        inspector_census = await inspector.admin.command(
            {"currentOp": 1, "$all": True}
        )
        import os

        config = json.loads(os.environ["PROVISION_MONGO_CONFIG_JSON"])
        writer_identities = {
            (
                config["users"]["application"],
                config["databases"]["application"],
            ): "api",
            (
                config["users"]["async_processing"],
                config["databases"]["async_processing"],
            ): "worker",
            (
                config["users"]["backup"],
                config["databases"]["application"],
            ): "maintenance",
            (
                config["users"]["restore"],
                config["databases"]["restore"],
            ): "maintenance",
            (
                config["users"]["restore_validation"],
                config["databases"]["restore"],
            ): "validator",
            (config["users"]["inspector"], "admin"): "inspector",
            (
                config["users"]["testing"],
                config["databases"]["testing"],
            ): "validator",
        }
        census = classify_currentop(
            inspector_census, writer_identities, context_ip=context_address
        )

        def effective_identity(client, uri_text, status, expected_user, expected_db):
            uri = urlsplit(uri_text)
            expected_host = uri.hostname
            expected_port = uri.port or 27017
            actual_address = client.address
            resolved = {
                str(ipaddress.ip_address(item[4][0]))
                for item in socket.getaddrinfo(
                    expected_host, expected_port, type=socket.SOCK_STREAM
                )
            }
            actual_host = (
                str(actual_address[0])
                if isinstance(actual_address, tuple) and len(actual_address) >= 2
                else None
            )
            try:
                normalized_actual_host = str(ipaddress.ip_address(actual_host))
            except (TypeError, ValueError):
                normalized_actual_host = None
            auth_users = status.get("authInfo", {}).get("authenticatedUsers", [])
            matches = (
                auth_users == [{"user": expected_user, "db": expected_db}]
                and isinstance(actual_address, tuple)
                and len(actual_address) >= 2
                and actual_address[1] == expected_port
                and (
                    actual_host == expected_host
                    or normalized_actual_host in resolved
                )
            )
            return {
                "matches": matches,
                "authenticated_user": auth_users[0].get("user") if len(auth_users) == 1 else None,
                "authenticated_database": auth_users[0].get("db") if len(auth_users) == 1 else None,
                "endpoint_address": (
                    f"{normalized_actual_host or (sorted(resolved)[0] if actual_host == expected_host else actual_host)}:{actual_address[1]}"
                    if isinstance(actual_address, tuple) and len(actual_address) >= 2
                    else None
                ),
            }

        restore_uri = urlsplit(os.environ["STAGE6_RESTORE_URI"])
        validation_uri = urlsplit(os.environ["STAGE6_VALIDATION_URI"])
        inspector_uri = urlsplit(os.environ["STAGE6_INSPECTOR_URI"])
        restore_effective = effective_identity(
            restore,
            os.environ["STAGE6_RESTORE_URI"],
            restore_status,
            unquote(restore_uri.username or ""),
            unquote(restore_uri.path.lstrip("/")),
        )
        validation_effective = effective_identity(
            validation,
            os.environ["STAGE6_VALIDATION_URI"],
            validation_status,
            unquote(validation_uri.username or ""),
            unquote(validation_uri.path.lstrip("/")),
        )
        inspector_effective = effective_identity(
            inspector,
            os.environ["STAGE6_INSPECTOR_URI"],
            inspector_status,
            unquote(inspector_uri.username or ""),
            unquote(inspector_uri.path.lstrip("/")),
        )

        # Explain plans check authorization without executing a write.
        restore_read_denied = await denied_by_mongodb(
            restore_db.command({"find": "processed_pdfs", "filter": {}})
        )
        validation_write_denied = await denied_by_mongodb(
            validation_db.command(
                {
                    "explain": {
                        "insert": "processed_pdfs",
                        "documents": [{"_id": "__b5_no_write__"}],
                    },
                    "verbosity": "queryPlanner",
                }
            )
        )
        print(
            json.dumps(
                {
                    "source_blocked": source_blocked,
                    "restore_authenticated": restore_effective["matches"],
                    "restore_username": restore_effective["authenticated_user"],
                    "restore_database": restore_effective["authenticated_database"],
                    "restore_endpoint": restore_effective["endpoint_address"],
                    "restore_list_collections": isinstance(
                        restore_collections, list
                    ),
                    "restore_read_denied": restore_read_denied,
                    "validation_authenticated": validation_effective["matches"],
                    "validation_username": validation_effective["authenticated_user"],
                    "validation_database": validation_effective["authenticated_database"],
                    "validation_endpoint": validation_effective["endpoint_address"],
                    "validation_read_access": read_result is None,
                    "validation_write_denied": validation_write_denied,
                    "inspector_authenticated": inspector_effective["matches"],
                    "inspector_username": inspector_effective["authenticated_user"],
                    "inspector_database": inspector_effective["authenticated_database"],
                    "inspector_endpoint": inspector_effective["endpoint_address"],
                    "inspector_privileges": inspector_status["authInfo"].get(
                        "authenticatedUserPrivileges", []
                    ),
                    "currentop_ok": True,
                    "currentop_count": census["operation_count"],
                    "api_active": census["api_active"],
                    "worker_active": census["worker_active"],
                    "maintenance_active": census["maintenance_active"],
                    "writer_connections_observed": census["writer_connections_observed"],
                    "no_writer_connections_observed": census["no_writer_connections_observed"],
                    "inspector_credentials_absent_from_writers": census[
                        "inspector_credentials_absent_from_writers"
                    ],
                    "mongo_version": version.get("version"),
                },
                sort_keys=True,
            )
        )
    finally:
        restore.close()
        validation.close()
        inspector.close()


def classify_currentop(
    census: dict, identities: dict, *, context_ip: str
) -> dict:
    """Probe-local strict census classifier; mirrors collector's tested contract."""
    if (
        not isinstance(census, dict)
        or census.get("ok") != 1
        or isinstance(census.get("ok"), bool)
        or not isinstance(census.get("inprog"), list)
    ):
        raise RuntimeError("MongoDB currentOp census is incomplete")
    active = {"api": False, "worker": False, "maintenance": False}
    writers = 0
    for operation in census["inprog"]:
        if (
            isinstance(operation, dict)
            and operation.get("client") is None
            and isinstance(operation.get("desc"), str)
            and operation["desc"]
        ):
            # MongoDB's own background threads have no client/auth principal.
            # They are not remote writer connections; require a stable server
            # thread description before excluding them from the client census.
            continue
        users = operation.get("effectiveUsers") if isinstance(operation, dict) else None
        app = (
            operation.get("clientMetadata", {})
            .get("application", {})
            .get("name")
            if isinstance(operation, dict)
            else None
        )
        client = operation.get("client") if isinstance(operation, dict) else None
        client_ip = client.rsplit(":", 1)[0] if isinstance(client, str) else None
        if not isinstance(operation, dict) or not isinstance(client, str):
            raise RuntimeError("MongoDB currentOp connection context is incomplete")
        if not isinstance(users, list) or not users:
            command = operation.get("command")
            command_keys = set(command) if isinstance(command, dict) else set()
            monitor_command = bool(command_keys) and command_keys.issubset(
                {"hello", "isMaster", "topologyVersion", "maxAwaitTimeMS", "$db"}
            )
            if (
                client_ip == context_ip
                and app in (
                    None,
                    "b5-preflight-restore",
                    "b5-preflight-validation",
                    "b5-preflight-inspector",
                )
                and (
                    monitor_command
                    or (
                        app
                        in (
                            "b5-preflight-restore",
                            "b5-preflight-validation",
                            "b5-preflight-inspector",
                        )
                        and not command_keys
                    )
                )
            ):
                continue
            if (
                client_ip == "127.0.0.1"
                and isinstance(app, str)
                and app.startswith("mongosh ")
                and monitor_command
            ):
                continue
            raise RuntimeError(
                "MongoDB currentOp has an unauthenticated unexpected connection"
            )
        if (
            len(users) != 1
            or not isinstance(users[0], dict)
            or not isinstance(app, str)
            or not app.strip()
            or not isinstance(operation.get("active"), bool)
            or not isinstance(operation.get("op"), (str, type(None)))
            or client_ip not in (context_ip, "127.0.0.1")
        ):
            raise RuntimeError("MongoDB currentOp identity/context is ambiguous")
        principal = (users[0].get("user"), users[0].get("db"))
        category = identities.get(principal)
        if category == "api" and app == "pdf-worker":
            category = "worker"
        if category not in {"api", "worker", "maintenance", "inspector", "validator"}:
            raise RuntimeError("MongoDB currentOp contains an unexpected identity")
        if category in active:
            writers += 1
            if operation["active"]:
                active[category] = True
    return {
        **{f"{key}_active": value for key, value in active.items()},
        "writer_connections_observed": writers,
        "no_writer_connections_observed": writers == 0,
        "inspector_credentials_absent_from_writers": writers > 0,
        "operation_count": len(census["inprog"]),
    }


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
