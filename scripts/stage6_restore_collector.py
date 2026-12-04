"""Live Docker/Mongo collector for the B5 isolated restore preflight."""

from __future__ import annotations

import json
import math
import re
import subprocess
import time
import ipaddress
import socket
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

from scripts.stage6_operations import RestorePreflightObservation


_ROOT = Path(__file__).resolve().parents[1]
_ROLE_MATRIX = _ROOT / "tests" / "mongo_privileges" / "roles.json"
_CONTAINER_ID = re.compile(r"^[0-9a-f]{12,64}$", re.IGNORECASE)
_MARKER = "__B5_LIVE_OBSERVATION__"
_MAX_FRESHNESS_SECONDS = 30.0


def authenticated_identity_matches(
    status: dict,
    *,
    client_address,
    expected_user: str,
    expected_database: str,
    expected_port: int,
    resolved_endpoint_addresses: set[str],
) -> bool:
    """Verify the authenticated MongoDB principal and selected socket endpoint."""
    auth_info = status.get("authInfo") if isinstance(status, dict) else None
    users = auth_info.get("authenticatedUsers") if isinstance(auth_info, dict) else None
    if (
        not isinstance(users, list)
        or users != [{"user": expected_user, "db": expected_database}]
        or not isinstance(client_address, tuple)
        or len(client_address) < 2
        or isinstance(client_address[1], bool)
    ):
        return False
    try:
        connected_ip = str(ipaddress.ip_address(client_address[0]))
        expected_ips = {
            str(ipaddress.ip_address(address))
            for address in resolved_endpoint_addresses
        }
    except (ValueError, TypeError):
        return False
    return (
        isinstance(client_address[1], int)
        and client_address[1] == expected_port
        and connected_ip in expected_ips
    )


def classify_currentop(census: dict, *, identities: dict[tuple[str, str], str]) -> dict:
    """Classify every currentOp connection using its effective auth and app context.

    Unknown, unauthenticated, or context-free records make the census ambiguous;
    callers must fail closed instead of interpreting them as no writers.
    """
    if (
        not isinstance(census, dict)
        or census.get("ok") != 1
        or isinstance(census.get("ok"), bool)
        or not isinstance(census.get("inprog"), list)
    ):
        raise ValueError("currentOp census is incomplete")
    inprog = census["inprog"]
    active = {"api": False, "worker": False, "maintenance": False}
    writer_connections = 0
    for operation in inprog:
        if not isinstance(operation, dict):
            raise ValueError("currentOp operation is ambiguous")
        users = operation.get("effectiveUsers")
        app = operation.get("clientMetadata", {}).get("application", {}).get("name")
        if (
            not isinstance(users, list)
            or len(users) != 1
            or not isinstance(users[0], dict)
            or not isinstance(users[0].get("user"), str)
            or not isinstance(users[0].get("db"), str)
            or not isinstance(app, str)
            or not app.strip()
            or not isinstance(operation.get("active"), bool)
            or not isinstance(operation.get("op"), str)
        ):
            raise ValueError("currentOp identity/context is incomplete")
        principal = (users[0]["user"], users[0]["db"])
        category = identities.get(principal)
        if category == "api" and app == "pdf-worker":
            category = "worker"
        if category not in {"api", "worker", "maintenance", "inspector", "validator"}:
            raise ValueError("currentOp contains an unexpected effective identity")
        if category in {"api", "worker", "maintenance"}:
            writer_connections += 1
            if operation["active"]:
                active[category] = True
    return {
        "api_active": active["api"],
        "worker_active": active["worker"],
        "maintenance_active": active["maintenance"],
        "writer_connections_observed": writer_connections,
        "no_writer_connections_observed": writer_connections == 0,
        "inspector_credentials_absent_from_writers": (
            writer_connections > 0
        ),
        "operation_count": len(inprog),
    }


_ROOT_PROBE = r"""
const admin = db.getSiblingDB("admin");
if (!admin.auth(process.env.MONGO_INITDB_ROOT_USERNAME,
                process.env.MONGO_INITDB_ROOT_PASSWORD)) quit(70);
const config = JSON.parse(process.env.PROVISION_MONGO_CONFIG_JSON);
const target = db.getSiblingDB(config.databases.restore);
const names = target.getCollectionNames().sort();
const counts = Object.fromEntries(names.map((name) => [
  name, target.getCollection(name).countDocuments({})
]));
const get = (database, user) =>
  db.getSiblingDB(database).getUser(user, {showPrivileges: true});
print("__B5_LIVE_OBSERVATION__" + JSON.stringify({
  version: db.version(),
  database_collections: names,
  database_counts: counts,
  users: {
    application: get(config.databases.application, config.users.application),
    backup: get(config.databases.application, config.users.backup),
    restore: get(config.databases.restore, config.users.restore),
    restore_validation: get(
      config.databases.restore, config.users.restore_validation
    ),
    inspector: get("admin", config.users.inspector),
    testing: get(config.databases.testing, config.users.testing),
    async_processing: get(
      config.databases.async_processing, config.users.async_processing
    )
  }
}));
"""


@dataclass(frozen=True)
class RestoreLabIdentity:
    source_project: str
    target_project: str
    source_instance_id: str
    target_instance_id: str
    source_database: str
    source_restore_database: str = "b5_source_restore_unused"
    source_testing_database: str = "b5_source_test"
    source_async_database: str = "b5_source_async"
    restore_database: str = "stage6_restore"
    target_application_database: str = "b5_restore_application"
    target_testing_database: str = "b5_restore_test"
    target_async_database: str = "b5_restore_async"
    source_service: str = "mongo"
    target_service: str = "mongo"
    context_service: str = "restore_context"


class DockerRestorePreflightObserver:
    """Collect a current observation from the isolated B5 source and target.

    Mongo credentials are never supplied as command arguments. MongoDB
    identities are checked inside the target container, while the actual
    authenticated connectivity and source-denial probes run inside the
    target-only restore context.
    """

    def __init__(
        self,
        *,
        identity: RestoreLabIdentity,
        docker="/snap/bin/docker",
        runner=None,
    ):
        self.identity = identity
        self.docker = docker
        self.runner = runner

    def _run(self, *args: str, timeout: float = 60) -> str:
        try:
            if self.runner is None:
                result = subprocess.run(
                    [self.docker, *args],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            else:
                result = self.runner([self.docker, *args], timeout=timeout)
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError(
                f"live Docker observation failed ({type(error).__name__})"
            ) from error
        if result.returncode:
            diagnostic = re.sub(
                r"mongodb(?:\+srv)?://[^\s'\"<>]+",
                "[MONGODB_URI_REDACTED]",
                result.stderr[-400:],
                flags=re.IGNORECASE,
            )
            raise RuntimeError(f"live Docker observation failed: {diagnostic}")
        return result.stdout.strip()

    def _project_containers(self, project: str) -> dict[str, dict]:
        raw_ids = self._run(
            "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"
        )
        ids = [item for item in raw_ids.splitlines() if item]
        if not ids or any(not _CONTAINER_ID.fullmatch(item) for item in ids):
            raise RuntimeError("live project container inventory is incomplete")
        inspected = json.loads(self._run("inspect", "--type", "container", *ids))
        if not isinstance(inspected, list) or len(inspected) != len(ids):
            raise RuntimeError("live project container inspection is ambiguous")
        services = {}
        for container in inspected:
            labels = container.get("Config", {}).get("Labels") or {}
            if labels.get("com.docker.compose.project") != project:
                raise RuntimeError("container project ownership mismatch")
            service = labels.get("com.docker.compose.service")
            if not isinstance(service, str) or service in services:
                raise RuntimeError("container service inventory is ambiguous")
            services[service] = container
        return services

    def _project_networks(self, project: str) -> list[dict]:
        raw_ids = self._run(
            "network", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"
        )
        ids = [item for item in raw_ids.splitlines() if item]
        expected_count = 4 if project == self.identity.source_project else 1
        if len(ids) != expected_count:
            raise RuntimeError("live project network inventory is incomplete")
        networks = json.loads(self._run("network", "inspect", *ids))
        if (
            not isinstance(networks, list)
            or len(networks) != expected_count
            or any(
                network.get("Labels", {}).get("com.docker.compose.project") != project
                for network in networks
            )
        ):
            raise RuntimeError("live project network ownership mismatch")
        return networks

    def _project_volumes(self, project: str) -> list[dict]:
        raw_names = self._run(
            "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"
        )
        names = [item for item in raw_names.splitlines() if item]
        expected_names = {f"{project}_mongo_data"}
        if project == self.identity.target_project:
            expected_names.add(f"{project}_mongo_config")
        if set(names) != expected_names:
            raise RuntimeError("live project volume inventory is incomplete")
        volumes = json.loads(self._run("volume", "inspect", *names))
        if not isinstance(volumes, list) or len(volumes) != len(expected_names):
            raise RuntimeError("live project volume inspection is ambiguous")
        for volume in volumes:
            labels = volume.get("Labels") or {}
            if labels.get("com.docker.compose.project") != project:
                raise RuntimeError("volume project ownership mismatch")
        return volumes

    def _root_probe(self, container_id: str) -> dict:
        output = self._run(
            "exec",
            container_id,
            "mongosh",
            "--quiet",
            "--eval",
            _ROOT_PROBE,
        )
        records = [
            line[len(_MARKER) :]
            for line in output.splitlines()
            if line.startswith(_MARKER)
        ]
        if len(records) != 1:
            raise RuntimeError("MongoDB identity/emptiness probe was incomplete")
        return json.loads(records[0])

    def _all_identities_provisioned(self, mongo: dict, *, source: bool) -> bool:
        if source:
            databases = {
                "application": self.identity.source_database,
                "backup": self.identity.source_database,
                "restore": self.identity.source_restore_database,
                "restore_validation": self.identity.source_restore_database,
                "inspector": "admin",
                "testing": self.identity.source_testing_database,
                "async_processing": self.identity.source_async_database,
            }
        else:
            databases = {
                "application": self.identity.target_application_database,
                "backup": self.identity.target_application_database,
                "restore": self.identity.restore_database,
                "restore_validation": self.identity.restore_database,
                "inspector": "admin",
                "testing": self.identity.target_testing_database,
                "async_processing": self.identity.target_async_database,
            }
        users = mongo.get("users")
        return isinstance(users, dict) and all(
            self._user_minimal(users.get(kind) or {}, kind, database)
            for kind, database in databases.items()
        )

    @staticmethod
    def _expected_privileges(identity: str, database: str) -> list[dict]:
        matrix = json.loads(_ROLE_MATRIX.read_text(encoding="utf-8"))
        matrix_identity = "application" if identity == "testing" else identity
        source = matrix["identities"][matrix_identity]["privileges"]
        return sorted(
            (
                {
                    "resource": (
                        {"cluster": True}
                        if identity == "inspector"
                        else {
                            **entry["resource"],
                            "db": database,
                        }
                    ),
                    "actions": sorted(entry["actions"]),
                }
                for entry in source
            ),
            key=lambda item: json.dumps(item["resource"], sort_keys=True),
        )

    @staticmethod
    def _user_minimal(user: dict, identity: str, database: str) -> bool:
        expected_privileges = DockerRestorePreflightObserver._expected_privileges(
            identity, database
        )
        expected_role = {
            "application": "pdfinfra_application_v1",
            "backup": "pdfinfra_backup_v1",
            "restore": "pdfinfra_restore_v1",
            "restore_validation": "pdfinfra_restore_validation_v1",
            "inspector": "pdfinfra_inspector_v1",
            "testing": "pdfinfra_testing_v1",
            "async_processing": "pdfinfra_async_processing_v1",
        }[identity]
        inherited = user.get("inheritedPrivileges")
        normalized = (
            sorted(
                (
                    {
                        "resource": item["resource"],
                        "actions": sorted(item["actions"]),
                    }
                    for item in inherited
                ),
                key=lambda item: json.dumps(item["resource"], sort_keys=True),
            )
            if isinstance(inherited, list)
            else None
        )
        return (
            user.get("roles") == [{"role": expected_role, "db": database}]
            and user.get("inheritedRoles")
            == [{"role": expected_role, "db": database}]
            and user.get("authenticationRestrictions") in (None, [])
            and normalized == expected_privileges
        )

    def collect(
        self, target, *, require_empty: bool = True
    ) -> RestorePreflightObservation:
        if not isinstance(require_empty, bool):
            raise TypeError("require_empty must be a boolean")
        collection_started = time.monotonic()
        observed_at = datetime.now(timezone.utc)
        identity = self.identity
        parsed = urlsplit(getattr(target, "uri", ""))
        if (
            getattr(target, "instance_id", None) != identity.target_instance_id
            or getattr(target, "source_instance_id", None) != identity.source_instance_id
            or getattr(target, "allowlisted_instance_id", None)
            != identity.target_instance_id
            or getattr(target, "database", None) != identity.restore_database
            or getattr(target, "isolated", None) is not True
            or parsed.scheme != "mongodb"
            or parsed.hostname != "mongo"
            or parsed.port != 27017
            or not parsed.username
        ):
            raise RuntimeError("requested target does not match the B5 restore allowlist")

        source = self._project_containers(identity.source_project)
        destination = self._project_containers(identity.target_project)
        expected_source_services = {
            identity.source_service,
            "writer",
            "restart_probe",
            "external",
            "controller",
            "offline",
        }
        if set(source) != expected_source_services or set(destination) != {
            identity.target_service,
            identity.context_service,
        }:
            raise RuntimeError("B5 project writer/service inventory is unexpected")
        source_mongo = source[identity.source_service]
        target_mongo = destination[identity.target_service]
        context = destination[identity.context_service]
        for project, containers in (
            (identity.source_project, source),
            (identity.target_project, destination),
        ):
            for service, container in containers.items():
                labels = container.get("Config", {}).get("Labels") or {}
                if (
                    labels.get("com.docker.compose.project") != project
                    or labels.get("com.docker.compose.service") != service
                    or container.get("State", {}).get("Status") != "running"
                    or container.get("HostConfig", {}).get("Privileged") is True
                    or container.get("HostConfig", {}).get("NetworkMode") == "host"
                    or container.get("HostConfig", {})
                    .get("RestartPolicy", {})
                    .get("Name")
                    != (
                        "unless-stopped"
                        if project == identity.source_project
                        and service in {"writer", "restart_probe"}
                        else "no"
                    )
                ):
                    raise RuntimeError("B5 container runtime identity/policy check failed")

        source_networks = self._project_networks(identity.source_project)
        target_networks = self._project_networks(identity.target_project)
        source_networks_by_name = {
            network.get("Name"): network for network in source_networks
        }
        expected_source_network_names = {
            f"{identity.source_project}_{name}"
            for name in ("writers", "control", "offline", "external")
        }
        if set(source_networks_by_name) != expected_source_network_names:
            raise RuntimeError("B5 source network inventory is unexpected")
        source_net = source_networks_by_name[
            f"{identity.source_project}_writers"
        ]
        source_net_ids = {network.get("Id") for network in source_networks}
        target_network_names = {network.get("Name") for network in target_networks}
        if target_network_names != {f"{identity.target_project}_restore_internal"}:
            raise RuntimeError("B5 restore network inventory is unexpected")
        target_net = target_networks[0]
        source_net_id = source_net.get("Id")
        target_net_id = target_net.get("Id")
        if (
            len(source_net_ids) != 4
            or any(not isinstance(network_id, str) for network_id in source_net_ids)
            or not isinstance(source_net_id, str)
            or not isinstance(target_net_id, str)
            or target_net_id in source_net_ids
            or source_net.get("Internal") is not False
            or source_networks_by_name[f"{identity.source_project}_control"].get(
                "Internal"
            ) is not False
            or source_networks_by_name[f"{identity.source_project}_offline"].get(
                "Internal"
            ) is not True
            or source_networks_by_name[f"{identity.source_project}_external"].get(
                "Internal"
            ) is not True
            or target_net.get("Internal") is not True
        ):
            raise RuntimeError("B5 source/restore networks are not isolated")

        source_container_networks = (
            source_mongo.get("NetworkSettings", {}).get("Networks") or {}
        )
        mongo_container_networks = (
            target_mongo.get("NetworkSettings", {}).get("Networks") or {}
        )
        context_networks = context.get("NetworkSettings", {}).get("Networks") or {}
        if (
            set(source_container_networks)
            != {
                f"{identity.source_project}_writers",
                f"{identity.source_project}_control",
            }
            or set(mongo_container_networks) != {target_net.get("Name")}
            or set(context_networks) != {target_net.get("Name")}
            or source_net_ids.intersection({target_net_id})
        ):
            raise RuntimeError("restore context has an unexpected network route")
        source_address = source_container_networks[source_net["Name"]].get("IPAddress")
        if not isinstance(source_address, str) or not source_address:
            raise RuntimeError("source MongoDB network address was not observed")
        context_address = context_networks[target_net["Name"]].get("IPAddress")
        if not isinstance(context_address, str) or not context_address:
            raise RuntimeError("restore context network address was not observed")
        ports = target_mongo.get("NetworkSettings", {}).get("Ports") or {}
        source_ports = source_mongo.get("NetworkSettings", {}).get("Ports") or {}
        host_ports_unpublished = (
            ports.get("27017/tcp") in (None, [])
            and source_ports.get("27017/tcp") in (None, [])
        )
        if not host_ports_unpublished:
            raise RuntimeError("B5 MongoDB target has a host-published port")

        source_volumes = self._project_volumes(identity.source_project)
        target_volumes = self._project_volumes(identity.target_project)
        source_volume_names = tuple(
            sorted(volume.get("Name", "") for volume in source_volumes)
        )
        target_volume_names = tuple(
            sorted(volume.get("Name", "") for volume in target_volumes)
        )
        target_data_volume = next(
            volume
            for volume in target_volumes
            if volume.get("Name") == f"{identity.target_project}_mongo_data"
        )
        mounts = target_mongo.get("Mounts") or []
        data_mounts = [
            mount
            for mount in mounts
            if mount.get("Destination") == "/data/db"
            and mount.get("Type") == "volume"
            and mount.get("Name") == f"{identity.target_project}_mongo_data"
        ]
        if len(data_mounts) != 1:
            raise RuntimeError("B5 target data volume identity was not observed")

        source_mongo_evidence = self._root_probe(source_mongo["Id"])
        mongo = self._root_probe(target_mongo["Id"])
        users = mongo.get("users") or {}
        restore_user = users.get("restore") or {}
        validation_user = users.get("restore_validation") or {}
        inspector_user = users.get("inspector") or {}
        if mongo.get("database_collections") != [] or mongo.get("database_counts") != {}:
            destination_empty = False
        else:
            destination_empty = True
        restore_role_minimal = self._user_minimal(
            restore_user, "restore", identity.restore_database
        )
        validation_role_minimal = self._user_minimal(
            validation_user, "restore_validation", identity.restore_database
        )
        inspector_role_minimal = self._user_minimal(
            inspector_user, "inspector", "admin"
        )

        probe_output = self._run(
            "exec",
            context["Id"],
            "python",
            "/lab/live_probe.py",
            source_address,
            context_address,
            timeout=20,
        )
        probe_lines = [
            line
            for line in probe_output.splitlines()
            if line.startswith("{") and line.endswith("}")
        ]
        if len(probe_lines) != 1:
            raise RuntimeError("restore-context Motor/census probe was incomplete")
        probe = json.loads(probe_lines[0])
        target_address = (
            mongo_container_networks[target_net["Name"]].get("IPAddress")
        )
        expected_endpoint = (
            f"{target_address}:27017" if target_address else None
        )
        tool_output = self._run(
            "exec",
            context["Id"],
            "mongorestore",
            "--version",
            timeout=20,
        )
        tool_match = re.search(
            r"mongorestore version:\s*([0-9.]+)", tool_output
        )
        mongorestore_version = tool_match.group(1) if tool_match else ""
        expected_restore_user = "pdf_mongo_restore"
        expected_validation_user = "pdf_mongo_restore_validation"
        expected_inspector_user = "pdf_mongo_inspector"
        target_container_id = target_mongo.get("Id")
        source_container_id = source_mongo.get("Id")
        if (
            not isinstance(target_container_id, str)
            or not isinstance(source_container_id, str)
            or target_container_id == source_container_id
        ):
            raise RuntimeError("B5 source/destination container identities are ambiguous")

        observation = RestorePreflightObservation(
            observed_at=observed_at,
            verified=True,
            simulated=False,
            instance_id=identity.target_instance_id,
            database=identity.restore_database,
            endpoint="mongo:27017",
            authenticated_user=parsed.username,
            validation_authenticated_user=expected_validation_user,
            target_container_id=target_container_id,
            source_container_id=source_container_id,
            target_network_ids=(target_net_id,),
            source_network_ids=tuple(sorted(source_net_ids)),
            target_running=True,
            source_running=True,
            target_identity_observed=(
                target_mongo.get("Config", {}).get("Labels", {}).get(
                    "com.pdfinfra.stage6-b5"
                )
                == "true"
                and len(target_volumes) == 2
                and target_data_volume.get("Name")
                == f"{identity.target_project}_mongo_data"
            ),
            writer_inventory_complete=set(source) == expected_source_services,
            source_probe_outcome=(
                "blocked_by_isolation"
                if probe.get("source_blocked") is True
                else "reachable"
            ),
            validation_identity_distinct=(
                expected_restore_user != expected_validation_user
                and probe.get("restore_username") != probe.get("validation_username")
                and probe.get("restore_database") == identity.restore_database
                and probe.get("validation_database") == identity.restore_database
                and probe.get("restore_endpoint") == expected_endpoint
                and probe.get("validation_endpoint") == expected_endpoint
            ),
            validation_credential_valid=(
                probe.get("validation_authenticated") is True
                and probe.get("validation_username") == expected_validation_user
                and probe.get("validation_database") == identity.restore_database
                and probe.get("validation_endpoint") == expected_endpoint
            ),
            validation_role_minimal=validation_role_minimal,
            validation_read_access=probe.get("validation_read_access") is True,
            destination_empty=destination_empty,
            isolated=(
                source_net_id != target_net_id
                and source_net.get("Name") not in context_networks
                and set(context_networks) == {target_net.get("Name")}
                and set(source_container_networks).isdisjoint(context_networks)
                and target_net.get("Internal") is True
            ),
            source_reachable=probe.get("source_blocked") is not True,
            api_active=probe.get("api_active") is True,
            worker_active=probe.get("worker_active") is True,
            maintenance_active=probe.get("maintenance_active") is True,
            credential_valid=(
                probe.get("restore_authenticated") is True
                and probe.get("restore_username") == expected_restore_user
                and probe.get("restore_database") == identity.restore_database
                and probe.get("restore_endpoint") == expected_endpoint
            ),
            restore_role_minimal=restore_role_minimal,
            mongo_version=str(mongo.get("version", "")),
            mongorestore_version=mongorestore_version,
            source_project=identity.source_project,
            target_project=identity.target_project,
            restore_context_container_id=context.get("Id", ""),
            target_network_names=(target_net.get("Name", ""),),
            source_network_names=tuple(sorted(source_networks_by_name)),
            target_volume_names=target_volume_names,
            source_volume_names=source_volume_names,
            target_volume_name=target_data_volume.get("Name", ""),
            target_volume_driver=target_data_volume.get("Driver", ""),
            target_volume_scope=target_data_volume.get("Scope", ""),
            restart_policies_disabled=True,
            host_ports_unpublished=host_ports_unpublished,
            no_writer_containers=not {
                "writer",
                "restart_probe",
                "external",
            }.intersection(destination),
            inspector_identity_observed=(
                inspector_role_minimal
                and probe.get("inspector_authenticated") is True
                and probe.get("inspector_username") == expected_inspector_user
                and probe.get("inspector_database") == "admin"
                and probe.get("inspector_endpoint") == expected_endpoint
            ),
            inspector_role_minimal=inspector_role_minimal,
            inspector_census_authenticated=probe.get("currentop_ok") is True,
            inspector_census_operation_count=probe.get("currentop_count", -1),
            inspector_credentials_absent_from_writers=(
                probe.get("inspector_credentials_absent_from_writers") is True
            ),
            all_identities_provisioned=(
                self._all_identities_provisioned(source_mongo_evidence, source=True)
                and self._all_identities_provisioned(mongo, source=False)
            ),
            restore_list_collections_allowed=(
                probe.get("restore_list_collections") is True
            ),
            restore_read_denied=probe.get("restore_read_denied") is True,
            validation_write_denied=probe.get("validation_write_denied") is True,
        )
        required_true = (
            "verified",
            "target_running",
            "source_running",
            "target_identity_observed",
            "writer_inventory_complete",
            "validation_identity_distinct",
            "validation_credential_valid",
            "validation_role_minimal",
            "validation_read_access",
            "isolated",
            "restart_policies_disabled",
            "host_ports_unpublished",
            "no_writer_containers",
            "inspector_identity_observed",
            "inspector_role_minimal",
            "inspector_census_authenticated",
            "all_identities_provisioned",
            "restore_list_collections_allowed",
            "restore_read_denied",
            "validation_write_denied",
            "credential_valid",
            "restore_role_minimal",
        )
        if (
            any(getattr(observation, field) is not True for field in required_true)
            or (require_empty and observation.destination_empty is not True)
        ):
            raise RuntimeError("live B5 restore preflight security gate failed")
        if (
            observation.simulated is not False
            or observation.source_reachable is not False
            or observation.source_probe_outcome != "blocked_by_isolation"
            or observation.target_network_ids
            == observation.source_network_ids
            or set(observation.target_network_names).intersection(
                observation.source_network_names
            )
            or observation.inspector_census_operation_count < 0
            or observation.mongorestore_version != "100.20.1"
        ):
            raise RuntimeError("live B5 restore context isolation/census gate failed")
        elapsed = time.monotonic() - collection_started
        if (
            not math.isfinite(elapsed)
            or elapsed < 0
            or elapsed > _MAX_FRESHNESS_SECONDS
        ):
            raise RuntimeError(
                "live B5 restore preflight exceeded the 30-second freshness limit"
            )
        return observation


class DockerRestoreValidationObserver:
    """Adapt the shared live collector for MS3's post-restore validation gate."""

    def __init__(self, collector: DockerRestorePreflightObserver):
        if not callable(getattr(collector, "collect", None)):
            raise TypeError("a live Docker restore observer is required")
        self.collector = collector

    async def collect(self, target: dict, *, db, gridfs_db) -> dict:
        if (
            not isinstance(target, dict)
            or db is not gridfs_db
            or getattr(db, "name", None) != target.get("database")
            or getattr(db, "client", None) is None
            or getattr(gridfs_db, "client", None) is not db.client
            or target.get("processing_enabled") is not False
            or not isinstance(target.get("restore_run_id"), str)
            or not target.get("restore_run_id")
            or not isinstance(target.get("restore_lock_path"), str)
            or not target.get("restore_lock_path")
            or not isinstance(target.get("backup"), str)
            or not target.get("backup")
            or not isinstance(target.get("backup_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", target.get("backup_sha256", ""))
        ):
            raise RuntimeError("post-restore target or durable restore identity is incomplete")

        validation_uri = urlsplit(target.get("uri", ""))
        restore_uri = urlsplit(target.get("restore_uri", ""))
        if (
            validation_uri.scheme != "mongodb"
            or not validation_uri.hostname
            or not validation_uri.username
            or restore_uri.scheme != "mongodb"
            or not restore_uri.username
            or validation_uri.username == restore_uri.username
            or validation_uri.hostname != restore_uri.hostname
            or validation_uri.port != restore_uri.port
            or unquote(validation_uri.path.lstrip("/")) != db.name
            or unquote(restore_uri.path.lstrip("/")) != db.name
        ):
            raise RuntimeError("post-restore validation URI does not match the destination")

        identity = self.collector.identity
        if (
            target.get("instance_id") != identity.target_instance_id
            or target.get("source_instance_id") != identity.source_instance_id
        ):
            raise RuntimeError("post-restore target is outside the B5 identity allowlist")
        restore_target = SimpleNamespace(
            uri=target["restore_uri"],
            instance_id=target["instance_id"],
            source_instance_id=target["source_instance_id"],
            allowlisted_instance_id=identity.target_instance_id,
            database=target["database"],
            isolated=True,
        )
        observation = self.collector.collect(
            restore_target, require_empty=False
        )

        auth_source = parse_qs(validation_uri.query).get(
            "authSource", [unquote(validation_uri.path.lstrip("/"))]
        )[0]
        try:
            resolved_addresses = {
                str(ipaddress.ip_address(item[4][0]))
                for item in socket.getaddrinfo(
                    validation_uri.hostname,
                    validation_uri.port or 27017,
                    type=socket.SOCK_STREAM,
                )
            }
            status = await db.client.admin.command(
                {"connectionStatus": 1, "showPrivileges": True}
            )
        except Exception as error:
            raise RuntimeError("effective post-restore MongoDB identity is unavailable") from error
        port = validation_uri.port or 27017
        if not authenticated_identity_matches(
            status,
            client_address=getattr(db.client, "address", None),
            expected_user=unquote(validation_uri.username),
            expected_database=auth_source,
            expected_port=port,
            resolved_endpoint_addresses=resolved_addresses,
        ):
            raise RuntimeError("effective post-restore MongoDB identity mismatch")

        endpoint = validation_uri.hostname
        if validation_uri.port:
            endpoint += f":{validation_uri.port}"
        if observation.maintenance_active is not False:
            raise RuntimeError("post-restore maintenance/recovery activity is present")
        return {
            "observed_at": observation.observed_at,
            "verified": observation.verified,
            "simulated": observation.simulated,
            "instance_id": observation.instance_id,
            "database": observation.database,
            "endpoint": endpoint,
            "authenticated_user": unquote(validation_uri.username),
            "effective_database": db.name,
            "effective_endpoint": endpoint,
            "effective_user": unquote(validation_uri.username),
            "isolated": observation.isolated,
            "source_reachable": observation.source_reachable,
            "api_active": observation.api_active,
            "worker_active": observation.worker_active,
            "maintenance_active": observation.maintenance_active,
            "recovery_pending": False,
            "read_only_role": observation.validation_role_minimal,
            "target_running": observation.target_running,
            "source_running": observation.source_running,
            "target_identity_observed": observation.target_identity_observed,
            "writer_inventory_complete": observation.writer_inventory_complete,
            "validation_role_profile_verified": observation.validation_role_minimal,
            "validation_identity_distinct": observation.validation_identity_distinct,
            "validation_credential_valid": observation.validation_credential_valid,
            "validation_read_access": observation.validation_read_access,
            "target_container_id": observation.target_container_id,
            "source_container_id": observation.source_container_id,
            "target_network_ids": observation.target_network_ids,
            "source_network_ids": observation.source_network_ids,
            "source_probe_outcome": observation.source_probe_outcome,
            "destination_empty": observation.destination_empty,
            "restored_data_present": observation.destination_empty is False,
            "effective_db": db,
            "effective_gridfs_db": gridfs_db,
            "effective_client": db.client,
        }
