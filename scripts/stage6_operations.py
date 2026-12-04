"""External composition for the existing MS3 A3/A4 maintenance components.

This module only wires infrastructure-owned dependencies. Backup and restore
algorithms, locks, journals, scheduling, publication, and validation remain in
pdfcrudservice. No live evidence is inferred from target configuration.
"""

from __future__ import annotations

import asyncio
import importlib
import ipaddress
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from scripts.mongo_network_isolation import CommandRunner
from scripts.offline_admin import run_offline_administration


_ENDPOINT_KEYS = {
    "host",
    "port",
    "container_id",
    "project",
    "network",
    "network_name",
    "network_id",
    "volume",
    "volume_driver",
    "volume_scope",
}
@dataclass(frozen=True)
class RestorePreflightObservation:
    """One collector's live readings; configuration alone cannot construct proof."""

    observed_at: datetime
    verified: bool
    simulated: bool
    instance_id: str
    database: str
    endpoint: str
    authenticated_user: str
    validation_authenticated_user: str
    target_container_id: str
    source_container_id: str
    target_network_ids: tuple[str, ...]
    source_network_ids: tuple[str, ...]
    target_running: bool
    source_running: bool
    target_identity_observed: bool
    writer_inventory_complete: bool
    source_probe_outcome: str
    validation_identity_distinct: bool
    validation_credential_valid: bool
    validation_role_minimal: bool
    validation_read_access: bool
    destination_empty: bool
    isolated: bool
    source_reachable: bool
    api_active: bool
    worker_active: bool
    maintenance_active: bool
    credential_valid: bool
    restore_role_minimal: bool
    mongo_version: str
    mongorestore_version: str
    source_project: str
    target_project: str
    restore_context_container_id: str
    target_network_names: tuple[str, ...]
    source_network_names: tuple[str, ...]
    target_volume_names: tuple[str, ...]
    source_volume_names: tuple[str, ...]
    target_volume_name: str
    target_volume_driver: str
    target_volume_scope: str
    restart_policies_disabled: bool
    host_ports_unpublished: bool
    no_writer_containers: bool
    inspector_identity_observed: bool
    inspector_role_minimal: bool
    inspector_census_authenticated: bool
    inspector_census_operation_count: int
    inspector_credentials_absent_from_writers: bool
    all_identities_provisioned: bool
    restore_list_collections_allowed: bool
    restore_read_denied: bool
    validation_write_denied: bool


class EffectiveRestorePreflightProvider:
    """Turn live, independently collected restore observations into A4 evidence.

    ``observer.collect(target)`` must interrogate the selected Docker/Mongo
    destination and restore context. There is deliberately no default observer:
    missing instrumentation fails closed instead of converting config into
    positive evidence.
    """

    def __init__(self, *, observer, allowlist: set[str]):
        if observer is None or not callable(getattr(observer, "collect", None)):
            raise TypeError("a live restore preflight observer is required")
        if not isinstance(allowlist, (set, frozenset)) or not allowlist:
            raise ValueError("an explicit non-empty restore instance allowlist is required")
        if any(not isinstance(item, str) or not item for item in allowlist):
            raise ValueError("restore allowlist contains an invalid instance identity")
        self.observer = observer
        self.allowlist = frozenset(allowlist)

    def inspect(self, target):
        observation = self.observer.collect(target)
        if not isinstance(observation, RestorePreflightObservation):
            raise RuntimeError("live restore preflight observation is incomplete")
        now = datetime.now(timezone.utc)
        observed_at = observation.observed_at
        if (
            observation.verified is not True
            or observation.simulated is not False
            or not isinstance(observed_at, datetime)
            or observed_at.tzinfo is None
            or observed_at > now
            or (now - observed_at).total_seconds() > 30
        ):
            raise RuntimeError("live restore preflight observation is unverified or stale")

        parsed = urlsplit(getattr(target, "uri", ""))
        endpoint = parsed.hostname or ""
        if parsed.port:
            endpoint += f":{parsed.port}"
        expected = {
            "instance_id": getattr(target, "instance_id", None),
            "database": getattr(target, "database", None),
            "endpoint": endpoint,
            "authenticated_user": parsed.username,
        }
        if (
            parsed.scheme != "mongodb"
            or not parsed.hostname
            or not parsed.username
            or not isinstance(target.instance_id, str)
            or target.instance_id not in self.allowlist
            or target.allowlisted_instance_id != target.instance_id
            or target.isolated is not True
            or target.instance_id == target.source_instance_id
            or any(getattr(observation, key) != value for key, value in expected.items())
            or not isinstance(observation.validation_authenticated_user, str)
            or not observation.validation_authenticated_user
            or observation.validation_authenticated_user == parsed.username
        ):
            raise RuntimeError("observed restore target is not the authorized destination")
        required = {
            "target_running": True,
            "source_running": True,
            "target_identity_observed": True,
            "writer_inventory_complete": True,
            "validation_identity_distinct": True,
            "validation_credential_valid": True,
            "validation_role_minimal": True,
            "validation_read_access": True,
            "isolated": True,
            "source_reachable": False,
            "api_active": False,
            "worker_active": False,
            "maintenance_active": False,
            "credential_valid": True,
            "restore_role_minimal": True,
            "restart_policies_disabled": True,
            "host_ports_unpublished": True,
            "no_writer_containers": True,
            "inspector_identity_observed": True,
            "inspector_role_minimal": True,
            "inspector_census_authenticated": True,
            "inspector_credentials_absent_from_writers": True,
            "all_identities_provisioned": True,
            "restore_list_collections_allowed": True,
            "restore_read_denied": True,
            "validation_write_denied": True,
        }
        if any(getattr(observation, key) is not value for key, value in required.items()):
            raise RuntimeError("live restore preflight security gate failed")
        if type(observation.destination_empty) is not bool:
            raise RuntimeError("live restore destination emptiness was not observed")
        target_networks = observation.target_network_ids
        source_networks = observation.source_network_ids
        if (
            not isinstance(observation.target_container_id, str)
            or not observation.target_container_id
            or not isinstance(observation.source_container_id, str)
            or not observation.source_container_id
            or observation.target_container_id == observation.source_container_id
            or not isinstance(target_networks, tuple)
            or not target_networks
            or not isinstance(source_networks, tuple)
            or not source_networks
            or any(not isinstance(item, str) or not item for item in (*target_networks, *source_networks))
            or set(target_networks).intersection(source_networks)
            or observation.source_probe_outcome != "blocked_by_isolation"
        ):
            raise RuntimeError("restore context isolation was not positively observed")
        if (
            not isinstance(observation.mongo_version, str)
            or not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", observation.mongo_version)
            or observation.mongorestore_version != "100.20.1"
        ):
            raise RuntimeError("live restore preflight tool/database versions are incompatible")
        if (
            observation.source_project == observation.target_project
            or not isinstance(observation.source_project, str)
            or not observation.source_project
            or not isinstance(observation.target_project, str)
            or not observation.target_project
            or not isinstance(observation.restore_context_container_id, str)
            or not observation.restore_context_container_id
            or not isinstance(observation.target_network_names, tuple)
            or not observation.target_network_names
            or not isinstance(observation.source_network_names, tuple)
            or not observation.source_network_names
            or set(observation.target_network_names).intersection(
                observation.source_network_names
            )
            or not isinstance(observation.target_volume_names, tuple)
            or not observation.target_volume_names
            or not isinstance(observation.source_volume_names, tuple)
            or not observation.source_volume_names
            or set(observation.target_volume_names).intersection(
                observation.source_volume_names
            )
            or not isinstance(observation.target_volume_name, str)
            or not observation.target_volume_name
            or not isinstance(observation.target_volume_driver, str)
            or not observation.target_volume_driver
            or not isinstance(observation.target_volume_scope, str)
            or not observation.target_volume_scope
            or isinstance(observation.inspector_census_operation_count, bool)
            or not isinstance(observation.inspector_census_operation_count, int)
            or observation.inspector_census_operation_count < 0
        ):
            raise RuntimeError("live restore infrastructure inventory is incomplete")

        runtime = importlib.import_module("src.maintenance.restore_runtime")
        return runtime.RestorePreflightEvidence(
            verified=True,
            simulated=False,
            observed_at=observed_at.astimezone(timezone.utc),
            details={
                **expected,
                **required,
                "destination_empty": observation.destination_empty,
                "validation_authenticated_user": (
                    observation.validation_authenticated_user
                ),
                "mongo_version": observation.mongo_version,
                "mongorestore_version": observation.mongorestore_version,
                "source_project": observation.source_project,
                "target_project": observation.target_project,
                "restore_context_container_id": (
                    observation.restore_context_container_id
                ),
                "target_network_ids": observation.target_network_ids,
                "source_network_ids": observation.source_network_ids,
                "target_network_names": observation.target_network_names,
                "source_network_names": observation.source_network_names,
                "target_volume_names": observation.target_volume_names,
                "source_volume_names": observation.source_volume_names,
                "target_volume_name": observation.target_volume_name,
                "target_volume_driver": observation.target_volume_driver,
                "target_volume_scope": observation.target_volume_scope,
                "restart_policies_disabled": True,
                "host_ports_unpublished": True,
                "no_writer_containers": True,
                "inspector_identity_observed": True,
                "inspector_role_minimal": True,
                "inspector_census_authenticated": True,
                "inspector_census_operation_count": (
                    observation.inspector_census_operation_count
                ),
                "inspector_credentials_absent_from_writers": True,
                "all_identities_provisioned": True,
                "restore_list_collections_allowed": True,
                "restore_read_denied": True,
                "validation_write_denied": True,
            },
        )


class EffectiveRestoreValidationPreflight:
    """A4 validation preflight bound to the actual Motor and GridFS objects."""

    def __init__(self, *, observer):
        if observer is None or not callable(getattr(observer, "collect", None)):
            raise TypeError("a live restore validation observer is required")
        self.observer = observer

    async def inspect(self, target: dict, *, db, gridfs_db) -> dict:
        result = self.observer.collect(target, db=db, gridfs_db=gridfs_db)
        if asyncio.iscoroutine(result):
            result = await result
        if not isinstance(result, Mapping):
            raise RuntimeError("live restore validation observation is incomplete")
        parsed = urlsplit(target.get("uri", ""))
        endpoint = parsed.hostname or ""
        if parsed.port:
            endpoint += f":{parsed.port}"
        boolean_requirements = {
            "verified": True,
            "simulated": False,
            "isolated": True,
            "source_reachable": False,
            "api_active": False,
            "worker_active": False,
            "maintenance_active": False,
            "recovery_pending": False,
            "read_only_role": True,
            "target_running": True,
            "source_running": True,
            "target_identity_observed": True,
            "writer_inventory_complete": True,
            "validation_role_profile_verified": True,
            "validation_identity_distinct": True,
            "validation_credential_valid": True,
            "validation_read_access": True,
        }
        scalar_requirements = {
            "instance_id": target.get("instance_id"),
            "database": target.get("database"),
            "authenticated_user": parsed.username,
            "effective_database": db.name,
            "effective_endpoint": endpoint,
            "effective_user": parsed.username,
            "endpoint": endpoint,
        }
        restore_uri = target.get("restore_uri")
        restore_user = urlsplit(restore_uri).username if isinstance(restore_uri, str) else None
        observed_at = result.get("observed_at")
        if (
            parsed.scheme != "mongodb"
            or not parsed.hostname
            or not parsed.username
            or not isinstance(restore_user, str)
            or restore_user == parsed.username
            or not isinstance(observed_at, datetime)
            or observed_at.tzinfo is None
            or observed_at > datetime.now(timezone.utc)
            or (datetime.now(timezone.utc) - observed_at).total_seconds() > 30
            or any(result.get(key) is not value for key, value in boolean_requirements.items())
            or any(result.get(key) != value for key, value in scalar_requirements.items())
        ):
            raise RuntimeError("live restore validator identity or isolation check failed")
        target_networks = result.get("target_network_ids")
        source_networks = result.get("source_network_ids")
        target_container_id = result.get("target_container_id")
        source_container_id = result.get("source_container_id")
        if (
            not isinstance(target_container_id, str)
            or not target_container_id
            or not isinstance(source_container_id, str)
            or not source_container_id
            or target_container_id == source_container_id
            or not isinstance(target_networks, (tuple, list))
            or not target_networks
            or not isinstance(source_networks, (tuple, list))
            or not source_networks
            or set(target_networks).intersection(source_networks)
            or result.get("source_probe_outcome") != "blocked_by_isolation"
        ):
            raise RuntimeError("restore validator network isolation is not verified")
        return {
            **boolean_requirements,
            **scalar_requirements,
            "effective_db": db,
            "effective_gridfs_db": gridfs_db,
            "effective_client": db.client,
        }


def build_b5_restore_preflight_provider(
    *,
    identity,
    docker="/snap/bin/docker",
    runner=None,
):
    """Compose A4's fail-closed provider with the live B5 Docker/Mongo collector."""
    from scripts.stage6_restore_collector import DockerRestorePreflightObserver

    collector = DockerRestorePreflightObserver(
        identity=identity,
        docker=docker,
        runner=runner,
    )

    class _RestoreStageNeutralObserver:
        """Collect truthful emptiness; MS3 selects pre- versus post-restore gate."""

        def collect(self, target):
            return collector.collect(target, require_empty=False)

    return EffectiveRestorePreflightProvider(
        observer=_RestoreStageNeutralObserver(),
        allowlist={identity.target_instance_id},
    )


def build_b5_restore_operations(
    *,
    identity,
    ms3_source,
    ms3_revision,
    context_container_id,
    mongo_container_id,
    network_name,
    restore_uri,
    validation_uri,
    backup_root,
    expected_backup_database="processed_pdfs",
    lock_path,
    evidence_path,
    report_path,
    audit_journal_path,
    python,
    operator_uid=None,
    operator_gid=None,
    nsenter="nsenter",
    setpriv="setpriv",
    docker_socket="/var/run/docker.sock",
    docker="/snap/bin/docker",
    runner=None,
    tools_image="mongo:8.0.38",
):
    """Compose the published MS3 restore and context-validation interfaces for B5.

    This constructs the workflow only. The restore remains an explicit later
    operation; no backup, restore, validation, or approval is run here.
    """
    source = Path(ms3_source).resolve()
    marker = source / ".source-revision"
    if (
        not marker.is_file()
        or marker.read_text(encoding="ascii").strip() != ms3_revision
        or not (source / "uv.lock").is_file()
    ):
        raise ValueError("the locked MS3 source snapshot is not verified")
    parsed_restore = urlsplit(restore_uri)
    parsed_validation = urlsplit(validation_uri)
    if (
        parsed_restore.scheme != "mongodb"
        or not parsed_restore.hostname
        or not parsed_restore.username
        or not parsed_restore.password
        or not parsed_restore.path
        or parsed_validation.scheme != "mongodb"
        or not parsed_validation.hostname
        or not parsed_validation.username
        or not parsed_validation.password
        or not parsed_validation.path
        or parsed_validation.username == parsed_restore.username
        or parsed_validation.hostname != parsed_restore.hostname
        or parsed_validation.port != parsed_restore.port
        or parsed_validation.path != parsed_restore.path
        or tools_image != "mongo:8.0.38"
    ):
        raise ValueError("B5 restore and read-only validation identities are incompatible")
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    importlib.invalidate_caches()

    context_module = importlib.import_module("src.maintenance.restore_context")
    restore_module = importlib.import_module("src.maintenance.backup_restore")
    runtime_module = importlib.import_module("src.maintenance.restore_runtime")
    context = context_module.RestoreContext(
        container_id=context_container_id,
        mongo_container_id=mongo_container_id,
        network=network_name,
        docker=docker,
    )
    facts = context.inspect()
    target_ip = facts.get("target_ip")
    if not isinstance(target_ip, str) or not target_ip:
        raise RuntimeError("B5 restore destination IP was not verified")

    userinfo = parsed_validation.netloc.rsplit("@", 1)[0]
    port = f":{parsed_validation.port}" if parsed_validation.port else ""
    read_only_uri = parsed_validation._replace(
        netloc=f"{userinfo}@{target_ip}{port}"
    ).geturl()

    allowlist = {identity.target_instance_id}
    provider = build_b5_restore_preflight_provider(
        identity=identity,
        docker=docker,
        runner=runner,
    )
    restore_runner = restore_module.DockerExecMongoRestoreRunner(
        context,
        image=tools_image,
        docker=docker,
    )
    if operator_uid is None and hasattr(os, "getuid"):
        uid = os.getuid()
        if uid == 0 and os.environ.get("SUDO_UID", "").isdigit():
            uid = int(os.environ["SUDO_UID"])
    else:
        uid = operator_uid
    if operator_gid is None and hasattr(os, "getgid"):
        gid = os.getgid()
        if gid == 0 and os.environ.get("SUDO_GID", "").isdigit():
            gid = int(os.environ["SUDO_GID"])
    else:
        gid = operator_gid
    validation_factory = runtime_module.RestoreContextValidationFactory(
        context,
        python=str(python),
        repository_root=source,
        operator_uid=uid,
        operator_gid=gid,
        evidence_path=evidence_path,
        report_path=report_path,
        audit_journal_path=audit_journal_path,
        operator_lock_path=lock_path,
        preflight_provider=provider,
        allowlist=allowlist,
        read_only_uri=read_only_uri,
        read_only_role="pdfinfra_restore_validation_v1",
        docker_socket=docker_socket,
        nsenter=nsenter,
        setpriv=setpriv,
    )
    workflow = runtime_module.build_isolated_restore(
        preflight_provider=provider,
        backup_root=backup_root,
        lock_path=lock_path,
        evidence_path=evidence_path,
        allowlist=allowlist,
        database_allowlist={identity.restore_database},
        expected_backup_database=expected_backup_database,
        runner=restore_runner,
    )
    return runtime_module.BackupRestoreWorkflow(
        restore=workflow,
        validator_factory=validation_factory,
    )


def build_offline_backup_runtime(
    config,
    *,
    offline_runtime_config,
    dump_runner,
    archive_verifier,
):
    """Construct A3's runtime and enforce its shared A2 lock/journal paths."""
    if dump_runner is None or archive_verifier is None:
        raise TypeError("A3 requires an explicit dump runner and archive verifier")
    lock = Path(config.lock_path).resolve()
    journal = Path(config.journal_path).resolve()
    if (
        lock != Path(offline_runtime_config.lock_path).resolve()
        or journal != Path(offline_runtime_config.journal_path).resolve()
    ):
        raise ValueError("backup must reuse the offline runtime lock and journal")
    mongo_data = config.mongo_data_directory
    if mongo_data is None or not str(mongo_data).strip():
        raise ValueError("the MongoDB data directory must be explicitly configured")
    mongo_path = Path(mongo_data).resolve()
    for name in ("destination_directory", "temporary_directory"):
        path = Path(getattr(config, name)).resolve()
        if path == mongo_path or path in mongo_path.parents or mongo_path in path.parents:
            raise ValueError(f"{name} must be separate from MongoDB data")
    module = importlib.import_module("src.maintenance.backup_runtime")
    return module.OfflineBackupRuntime(
        config,
        dump_runner=dump_runner,
        archive_verifier=archive_verifier,
    )


def build_backup_dependencies(
    *,
    compose_config: Mapping[str, object],
    runner: CommandRunner,
    mongo_version: str,
    dump_runner=None,
    archive_verifier=None,
):
    """Use MS3's Docker runner/verifier when the caller supplies no test doubles."""
    module = importlib.import_module("src.maintenance.backup_dump")
    selected_dump_runner = dump_runner or _ComposeOfflineDumpRunner(
        compose_config, runner, module
    )
    if not isinstance(mongo_version, str) or not re.fullmatch(
        r"\d+\.\d+(?:\.\d+)?", mongo_version
    ):
        raise ValueError("an explicit MongoDB version is required for archive verification")
    selected_verifier = archive_verifier or module.DockerMongoRestoreVerifier(
        image=f"mongo:{mongo_version}"
    )
    return selected_dump_runner, selected_verifier


class _ComposeOfflineDumpRunner:
    """Resolve the active offline service then delegate all dump work to A3."""

    def __init__(self, config: Mapping[str, object], runner: CommandRunner, module):
        self.config = config
        self.runner = runner
        self.module = module
        self._version_container: str | None = None

    async def _delegate(self, *, timeout: float, starting: bool):
        required = ("project", "project_directory", "compose_file")
        if any(key not in self.config for key in required):
            raise ValueError("explicit Compose target is required for mongodump")
        argv = [
            "docker", "compose",
            "--project-directory", str(self.config["project_directory"]),
            "-p", str(self.config["project"]),
            "-f", str(self.config["compose_file"]),
            "--profile", "offline",
            "ps", "-q", "offline",
        ]
        output = await self.runner.run(argv, timeout=timeout, mutating=False)
        ids = [line.strip() for line in output.splitlines() if line.strip()]
        if len(ids) != 1 or not re.fullmatch(r"[0-9a-fA-F]{12,64}", ids[0]):
            raise RuntimeError("the active offline Mongo client container is ambiguous")
        container_id = ids[0]
        if starting and self._version_container != container_id:
            raise RuntimeError("offline client identity changed after tool version check")
        delegate = self.module.DockerExecMongoDumpRunner(container_id)
        if not starting:
            self._version_container = container_id
        return delegate

    async def version(self, *, timeout: float) -> str:
        delegate = await self._delegate(timeout=timeout, starting=False)
        return await delegate.version(timeout=timeout)

    async def start(self, *, config: bytes, database: str, collections: tuple[str, ...]):
        delegate = await self._delegate(
            timeout=float(getattr(self.config, "timeout_seconds", 30)),
            starting=True,
        )
        return await delegate.start(
            config=config,
            database=database,
            collections=collections,
        )


async def _open_verified_window(
    adapter,
    *,
    offline_runtime_config,
    controller_settings,
):
    maintenance_module = importlib.import_module("src.maintenance.offline_maintenance")
    adapter_module = importlib.import_module("src.maintenance.docker_offline_adapter")
    adapted = adapter_module.DockerOfflineAdapter(adapter)
    result = await maintenance_module.OfflineMaintenance(
        adapted,
        lock_path=offline_runtime_config.lock_path,
        journal_path=offline_runtime_config.journal_path,
        settings=controller_settings,
    ).run()
    window = result.window
    if (
        window is None
        or result.phase is not maintenance_module.Phase.RECONCILE
        or result.safe_to_mutate is not False
    ):
        raise RuntimeError("offline maintenance did not authorize an ephemeral window")
    try:
        evidence = await adapted.probe_offline_allowed()
        endpoint = evidence.details.get("mongo_endpoint")
        if (
            evidence.operation != "probe_offline_allowed"
            or evidence.verified is not True
            or evidence.simulated is not False
            or evidence.details.get("connection_allowed") is not True
            or not isinstance(endpoint, dict)
            or set(endpoint) != _ENDPOINT_KEYS
            or not isinstance(endpoint.get("host"), str)
            or not isinstance(endpoint.get("port"), int)
            or isinstance(endpoint.get("port"), bool)
            or not 1 <= endpoint["port"] <= 65535
        ):
            raise RuntimeError("offline Mongo endpoint evidence is incomplete")
        ipaddress.ip_address(endpoint["host"])
        window.bind_mongo_endpoint(evidence)
        await window.assert_active()
        return window
    except BaseException:
        await window.revoke("backup window endpoint verification failed")
        raise


def _backup_factory(
    backup_config,
    offline_runtime_config,
    *,
    compose_config,
    runner,
    dump_runner,
    archive_verifier,
):
    if dump_runner is None or archive_verifier is None:
        dump_runner, archive_verifier = build_backup_dependencies(
            compose_config=compose_config,
            runner=runner,
            mongo_version=backup_config.mongo_version,
            dump_runner=dump_runner,
            archive_verifier=archive_verifier,
        )
    return build_offline_backup_runtime(
        backup_config,
        offline_runtime_config=offline_runtime_config,
        dump_runner=dump_runner,
        archive_verifier=archive_verifier,
    )


async def run_offline_backup_once(
    config: Mapping[str, object],
    *,
    offline_runtime_config,
    controller_settings,
    backup_config,
    runner: CommandRunner,
    adapter=None,
    dump_runner=None,
    archive_verifier=None,
):
    """Run exactly one A3 backup inside a newly opened, shared A2/A1 window."""

    async def runtime(infrastructure_adapter):
        selected_adapter = adapter or infrastructure_adapter
        backup = _backup_factory(
            backup_config,
            offline_runtime_config,
            compose_config=config,
            runner=runner,
            dump_runner=dump_runner,
            archive_verifier=archive_verifier,
        )
        window = await _open_verified_window(
            selected_adapter,
            offline_runtime_config=offline_runtime_config,
            controller_settings=controller_settings,
        )
        try:
            return await backup.run_once(window)
        finally:
            await window.close()

    return await run_offline_administration(
        config,
        runner=runner,
        runtime=runtime,
    )


async def run_offline_backup_scheduler(
    config: Mapping[str, object],
    *,
    offline_runtime_config,
    controller_settings,
    backup_config,
    runner: CommandRunner,
    adapter=None,
    dump_runner=None,
    archive_verifier=None,
):
    """Delegate opt-in scheduling to A3; every scheduled run opens a fresh window."""

    async def runtime(infrastructure_adapter):
        selected_adapter = adapter or infrastructure_adapter
        backup = _backup_factory(
            backup_config,
            offline_runtime_config,
            compose_config=config,
            runner=runner,
            dump_runner=dump_runner,
            archive_verifier=archive_verifier,
        )

        async def open_window():
            return await _open_verified_window(
                selected_adapter,
                offline_runtime_config=offline_runtime_config,
                controller_settings=controller_settings,
            )

        return await backup.run_daily(open_window)

    return await run_offline_administration(
        config,
        runner=runner,
        runtime=runtime,
    )


class BackupRestoreOperations:
    """Resource-safe outer boundary around MS3's synchronous/asynchronous A4 API."""

    def __init__(self, workflow, validator_factory):
        self.workflow = workflow
        self.validator_factory = validator_factory

    def restore_backup(self, *args, **kwargs):
        return self.workflow.restore_backup(*args, **kwargs)

    @staticmethod
    def validation_target(target, restore_evidence):
        module = importlib.import_module("src.maintenance.restore_runtime")
        return module.BackupRestoreWorkflow.validation_target(target, restore_evidence)

    async def validate(self, *, target):
        try:
            return await self.workflow.validate(target=target)
        finally:
            self.validator_factory.close_last()

    async def approve(self, *, target, validation_id, confirmation):
        try:
            return await self.workflow.approve(
                target=target,
                validation_id=validation_id,
                confirmation=confirmation,
            )
        finally:
            self.validator_factory.close_last()


class _RestoredMongoValidatorFactory:
    def __init__(
        self,
        *,
        validation_uri,
        allowlist,
        evidence_path,
        report_path,
        preflight,
        operator_lock_path,
        audit_journal_path,
        batch_size,
        max_details,
        client_factory=None,
    ):
        self.validation_uri = validation_uri
        self.allowlist = set(allowlist)
        self.evidence_path = evidence_path
        self.report_path = report_path
        self.preflight = preflight
        self.operator_lock_path = operator_lock_path
        self.audit_journal_path = audit_journal_path
        self.batch_size = batch_size
        self.max_details = max_details
        self.client_factory = client_factory
        self._last_client = None

    def __call__(self, *, target: dict):
        module = importlib.import_module("src.maintenance.restore_validation")
        parsed_restore = urlsplit(target.get("uri", ""))
        parsed_validation = urlsplit(self.validation_uri)
        target_database = target.get("database")
        if (
            parsed_validation.scheme != "mongodb"
            or not parsed_validation.hostname
            or not parsed_validation.username
            or parsed_validation.username == parsed_restore.username
            or parsed_validation.hostname != parsed_restore.hostname
            or parsed_validation.port != parsed_restore.port
            or parsed_validation.path.strip("/") != target_database
        ):
            raise ValueError("read-only validator URI must identify the same isolated target")
        selected_target = {
            **target,
            "restore_uri": target["uri"],
            "uri": self.validation_uri,
        }
        if self.client_factory is None:
            from motor.motor_asyncio import AsyncIOMotorClient

            factory = AsyncIOMotorClient
        else:
            factory = self.client_factory
        client = factory(
            self.validation_uri,
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=3000,
        )
        self._last_client = client
        try:
            db = client[target_database]
            return module.RestoredMongoValidator(
                db=db,
                target=selected_target,
                allowlist=self.allowlist,
                evidence_path=self.evidence_path,
                report_path=self.report_path,
                preflight=self.preflight,
                operator_lock_path=self.operator_lock_path,
                audit_journal_path=self.audit_journal_path,
                batch_size=self.batch_size,
                max_details=self.max_details,
            )
        except BaseException:
            self.close_last()
            raise

    def close_last(self):
        client, self._last_client = self._last_client, None
        if client is not None:
            client.close()


def build_restored_mongo_validator_factory(
    *,
    validation_uri,
    allowlist,
    evidence_path,
    report_path,
    preflight,
    operator_lock_path,
    audit_journal_path,
    batch_size=32,
    max_details=500,
    client_factory=None,
):
    """Build A4's validator factory using a separate read-only URI and same lock."""
    return _RestoredMongoValidatorFactory(
        validation_uri=validation_uri,
        allowlist=allowlist,
        evidence_path=evidence_path,
        report_path=report_path,
        preflight=preflight,
        operator_lock_path=operator_lock_path,
        audit_journal_path=audit_journal_path,
        batch_size=batch_size,
        max_details=max_details,
        client_factory=client_factory,
    )


def build_backup_restore_workflow(
    *,
    backup_root,
    lock_path,
    evidence_path,
    allowlist,
    database_allowlist,
    preflight_provider,
    restore_runner=None,
    validator_factory,
    timeout_seconds=600,
    max_archive_bytes=10 * 1024**3,
):
    """Compose A4's restore gate and workflow without reimplementing its lifecycle."""
    restore_module = importlib.import_module("src.maintenance.backup_restore")
    runtime_module = importlib.import_module("src.maintenance.restore_runtime")
    if restore_runner is None:
        restore_runner = restore_module.SubprocessMongoRestoreRunner()
    restore = runtime_module.build_isolated_restore(
        preflight_provider=preflight_provider,
        backup_root=backup_root,
        lock_path=lock_path,
        evidence_path=evidence_path,
        allowlist=set(allowlist),
        database_allowlist=set(database_allowlist),
        runner=restore_runner,
        timeout_seconds=timeout_seconds,
        max_archive_bytes=max_archive_bytes,
    )
    workflow = runtime_module.BackupRestoreWorkflow(
        restore=restore,
        validator_factory=validator_factory,
    )
    return BackupRestoreOperations(workflow, validator_factory)
