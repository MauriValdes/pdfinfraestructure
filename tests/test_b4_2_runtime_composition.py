"""Contract tests for the external A3/A4 composition boundary (no live services)."""

import asyncio
import importlib
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


def _ms3_module(monkeypatch, name, **attrs):
    module = ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def _config(tmp_path, *, enabled=True):
    return SimpleNamespace(
        enabled=enabled,
        destination_directory=tmp_path / "backups",
        temporary_directory=tmp_path / "private-tmp",
        lock_path=tmp_path / "shared" / "operator.lock",
        journal_path=tmp_path / "shared" / "offline.jsonl",
        mongo_data_directory=tmp_path / "mongo" / "data",
        request=SimpleNamespace(
            uri="mongodb://backup:placeholder@mongo:27017/pdf_database_dev",
            database="pdf_database_dev",
            collections=("processed_pdfs", "fs.files", "fs.chunks"),
        ),
        mongo_version="8.0.38",
        daily_time=SimpleNamespace(hour=2, minute=0),
        temporary_limit_bytes=1024,
        timeout_seconds=30,
        max_archive_bytes=2048,
    )


def _offline_config(tmp_path):
    return SimpleNamespace(
        lock_path=tmp_path / "shared" / "operator.lock",
        journal_path=tmp_path / "shared" / "offline.jsonl",
    )


def test_backup_factory_uses_ms3_runtime_without_reimplementing_a3(tmp_path, monkeypatch):
    calls = []

    class OfflineBackupRuntime:
        def __init__(self, config, **dependencies):
            self.config = config
            calls.append((config, dependencies))

    _ms3_module(
        monkeypatch,
        "src",
    )
    _ms3_module(monkeypatch, "src.maintenance")
    _ms3_module(
        monkeypatch,
        "src.maintenance.backup_runtime",
        OfflineBackupRuntime=OfflineBackupRuntime,
    )
    admin = importlib.import_module("scripts.stage6_operations")
    dump_runner, archive_verifier = object(), object()
    built = admin.build_offline_backup_runtime(
        _config(tmp_path),
        offline_runtime_config=_offline_config(tmp_path),
        dump_runner=dump_runner,
        archive_verifier=archive_verifier,
    )

    assert isinstance(built, OfflineBackupRuntime)
    assert calls == [
        (
            built.config,
            {
                "dump_runner": dump_runner,
                "archive_verifier": archive_verifier,
            },
        )
    ]
    assert built.config.enabled is True


def test_backup_administration_opens_one_verified_window_and_closes_after_run(
    tmp_path, monkeypatch
):
    calls = []

    class FakeBackupRuntime:
        def __init__(self, *_args, **_kwargs):
            self.config = _config(tmp_path)

        async def run_once(self, window):
            calls.append(("run_once", window))
            return Path("published-backup")

    class FakeMaintenance:
        def __init__(self, adapter, **kwargs):
            calls.append(("maintenance", adapter, kwargs))

        async def run(self):
            return SimpleNamespace(
                window=window,
                phase=phase,
                safe_to_mutate=False,
                reason="verified",
            )

    class Window:
        closed = 0

        def bind_mongo_endpoint(self, _evidence):
            pass

        async def assert_active(self):
            pass

        async def close(self):
            self.closed += 1

        async def revoke(self, _reason):
            self.closed += 100

    class Adapted:
        async def probe_offline_allowed(self):
            return SimpleNamespace(
                operation="probe_offline_allowed",
                verified=True,
                simulated=False,
                details={
                    "connection_allowed": True,
                    "mongo_endpoint": {
                        "host": "127.0.0.1",
                        "port": 27017,
                        "container_id": "a" * 64,
                        "project": "fixture",
                        "network": "db_net",
                        "network_name": "fixture_db_net",
                        "network_id": "b" * 64,
                        "volume": "fixture_data",
                        "volume_driver": "local",
                        "volume_scope": "local",
                    },
                },
            )

    window = Window()
    phase = object()
    _ms3_module(monkeypatch, "src")
    _ms3_module(monkeypatch, "src.maintenance")
    _ms3_module(
        monkeypatch,
        "src.maintenance.offline_maintenance",
        OfflineMaintenance=FakeMaintenance,
        OfflineSettings=object,
        Phase=SimpleNamespace(RECONCILE=phase),
    )
    _ms3_module(
        monkeypatch,
        "src.maintenance.docker_offline_adapter",
        DockerOfflineAdapter=lambda _adapter: Adapted(),
    )
    _ms3_module(
        monkeypatch,
        "src.maintenance.backup_runtime",
        OfflineBackupRuntime=FakeBackupRuntime,
    )
    admin = importlib.import_module("scripts.stage6_operations")
    async def invoke(_config, *, runner, runtime):
        return await runtime(object())

    monkeypatch.setattr(admin, "run_offline_administration", invoke)
    result = asyncio.run(
        admin.run_offline_backup_once(
            {"project": "fixture"},
            offline_runtime_config=_offline_config(tmp_path),
            controller_settings=object(),
            backup_config=_config(tmp_path),
            dump_runner=object(),
            archive_verifier=object(),
            adapter=object(),
            runner=object(),
        )
    )

    assert result == Path("published-backup")
    assert ("run_once", window) in calls
    assert window.closed == 1


def test_backup_scheduler_delegates_window_lifecycle_to_a3(tmp_path, monkeypatch):
    events = []
    phase = object()

    class FakeBackupRuntime:
        def __init__(self, *_args, **_kwargs):
            self.config = _config(tmp_path)

        async def run_daily(self, open_window):
            window = await open_window()
            events.append(("window", window))

    class FakeMaintenance:
        def __init__(self, *_args, **_kwargs):
            pass

        async def run(self):
            return SimpleNamespace(
                window=window,
                phase=phase,
                safe_to_mutate=False,
                reason="verified",
            )

    class Window:
        def bind_mongo_endpoint(self, _evidence):
            pass

        async def assert_active(self):
            pass

        async def revoke(self, _reason):
            pass

    class Adapted:
        async def probe_offline_allowed(self):
            return SimpleNamespace(
                operation="probe_offline_allowed",
                verified=True,
                simulated=False,
                details={
                    "connection_allowed": True,
                    "mongo_endpoint": {
                        "host": "127.0.0.1",
                        "port": 27017,
                        "container_id": "a" * 64,
                        "project": "fixture",
                        "network": "db_net",
                        "network_name": "fixture_db_net",
                        "network_id": "b" * 64,
                        "volume": "fixture_data",
                        "volume_driver": "local",
                        "volume_scope": "local",
                    },
                },
            )

    window = Window()
    _ms3_module(monkeypatch, "src")
    _ms3_module(monkeypatch, "src.maintenance")
    _ms3_module(
        monkeypatch,
        "src.maintenance.offline_maintenance",
        OfflineMaintenance=FakeMaintenance,
        OfflineSettings=object,
        Phase=SimpleNamespace(RECONCILE=phase),
    )
    _ms3_module(
        monkeypatch,
        "src.maintenance.docker_offline_adapter",
        DockerOfflineAdapter=lambda _adapter: Adapted(),
    )
    _ms3_module(
        monkeypatch,
        "src.maintenance.backup_runtime",
        OfflineBackupRuntime=FakeBackupRuntime,
    )
    admin = importlib.import_module("scripts.stage6_operations")
    async def invoke(_config, *, runner, runtime):
        return await runtime(object())

    monkeypatch.setattr(admin, "run_offline_administration", invoke)
    asyncio.run(
        admin.run_offline_backup_scheduler(
            {"project": "fixture"},
            offline_runtime_config=_offline_config(tmp_path),
            controller_settings=object(),
            backup_config=_config(tmp_path),
            dump_runner=object(),
            archive_verifier=object(),
            adapter=object(),
            runner=object(),
        )
    )
    assert len(events) == 1


def test_restore_preflight_requires_current_observed_complete_allowlisted_evidence(
    monkeypatch,
):
    from scripts.stage6_operations import (
        EffectiveRestorePreflightProvider,
        RestorePreflightObservation,
    )

    target = SimpleNamespace(
        uri="mongodb://restore_user:placeholder@restore-host:27017/stage6_restore",
        instance_id="target-uuid",
        allowlisted_instance_id="target-uuid",
        database="stage6_restore",
        isolated=True,
        source_instance_id="source-uuid",
    )
    observation = RestorePreflightObservation(
        observed_at=datetime.now(timezone.utc),
        verified=True,
        simulated=False,
        instance_id="target-uuid",
        database="stage6_restore",
        endpoint="restore-host:27017",
        authenticated_user="restore_user",
        validation_authenticated_user="read_validator",
        target_container_id="a" * 64,
        source_container_id="b" * 64,
        target_network_ids=("restore-isolated",),
        source_network_ids=("source-app",),
        target_running=True,
        source_running=True,
        target_identity_observed=True,
        writer_inventory_complete=True,
        source_probe_outcome="blocked_by_isolation",
        validation_identity_distinct=True,
        validation_credential_valid=True,
        validation_role_minimal=True,
        validation_read_access=True,
        destination_empty=True,
        isolated=True,
        source_reachable=False,
        api_active=False,
        worker_active=False,
        maintenance_active=False,
        credential_valid=True,
        restore_role_minimal=True,
        mongo_version="8.0.38",
        mongorestore_version="100.20.1",
        source_project="source-project",
        target_project="target-project",
        restore_context_container_id="c" * 64,
        target_network_names=("restore-isolated",),
        source_network_names=("source-app",),
        target_volume_names=("target-project_mongo_data",),
        source_volume_names=("source-project_mongo_data",),
        target_volume_name="target-project_mongo_data",
        target_volume_driver="local",
        target_volume_scope="local",
        restart_policies_disabled=True,
        host_ports_unpublished=True,
        no_writer_containers=True,
        inspector_identity_observed=True,
        inspector_role_minimal=True,
        inspector_census_authenticated=True,
        inspector_census_operation_count=0,
        inspector_credentials_absent_from_writers=True,
        all_identities_provisioned=True,
        restore_list_collections_allowed=True,
        restore_read_denied=True,
        validation_write_denied=True,
    )

    class Observer:
        def collect(self, selected_target):
            assert selected_target is target
            return observation

    _ms3_module(
        monkeypatch,
        "src.maintenance.restore_runtime",
        RestorePreflightEvidence=lambda **values: SimpleNamespace(**values),
    )
    evidence = EffectiveRestorePreflightProvider(
        observer=Observer(), allowlist={"target-uuid"}
    ).inspect(target)
    assert evidence.verified is True
    assert evidence.simulated is False
    assert evidence.details["destination_empty"] is True
    assert evidence.details["source_reachable"] is False
    assert evidence.details["inspector_role_minimal"] is True
    assert evidence.details["mongorestore_version"] == "100.20.1"
    assert evidence.details["target_network_ids"] == ("restore-isolated",)
    assert evidence.details["source_volume_names"] == (
        "source-project_mongo_data",
    )
    post_restore_observation = replace(observation, destination_empty=False)

    class PostRestoreObserver:
        def collect(self, selected_target):
            assert selected_target is target
            return post_restore_observation

    post_restore_evidence = EffectiveRestorePreflightProvider(
        observer=PostRestoreObserver(), allowlist={"target-uuid"}
    ).inspect(target)
    assert post_restore_evidence.details["destination_empty"] is False


@pytest.mark.parametrize(
    "change",
    [
        {"isolated": False},
        {"source_reachable": True},
        {"api_active": True},
        {"worker_active": True},
        {"maintenance_active": True},
        {"credential_valid": False},
        {"restore_role_minimal": False},
        {"target_running": False},
        {"source_running": False},
        {"target_identity_observed": False},
        {"writer_inventory_complete": False},
        {"validation_identity_distinct": False},
        {"validation_credential_valid": False},
        {"validation_role_minimal": False},
        {"validation_read_access": False},
        {"inspector_role_minimal": False},
        {"inspector_census_authenticated": False},
        {"inspector_credentials_absent_from_writers": False},
        {"all_identities_provisioned": False},
        {"restore_read_denied": False},
        {"validation_write_denied": False},
        {"restart_policies_disabled": False},
        {"host_ports_unpublished": False},
        {"validation_authenticated_user": "restore_user"},
        {"source_probe_outcome": "authentication_failed"},
        {"source_network_ids": ("restore-isolated",)},
        {"source_network_names": ("restore-isolated",)},
        {"source_volume_names": ("target-project_mongo_data",)},
        {"instance_id": "other-target"},
        {"authenticated_user": "wrong-user"},
        {"observed_at": datetime.now(timezone.utc) - timedelta(seconds=31)},
        {"mongo_version": ""},
        {"mongorestore_version": "100.20.0"},
    ],
)
def test_restore_preflight_never_upgrades_bad_or_stale_observation(change):
    from scripts.stage6_operations import (
        EffectiveRestorePreflightProvider,
        RestorePreflightObservation,
    )

    target = SimpleNamespace(
        uri="mongodb://restore_user:placeholder@restore-host:27017/stage6_restore",
        instance_id="target-uuid",
        allowlisted_instance_id="target-uuid",
        database="stage6_restore",
        isolated=True,
        source_instance_id="source-uuid",
    )
    observation = RestorePreflightObservation(
        observed_at=datetime.now(timezone.utc),
        verified=True,
        simulated=False,
        instance_id="target-uuid",
        database="stage6_restore",
        endpoint="restore-host:27017",
        authenticated_user="restore_user",
        validation_authenticated_user="read_validator",
        target_container_id="a" * 64,
        source_container_id="b" * 64,
        target_network_ids=("restore-isolated",),
        source_network_ids=("source-app",),
        target_running=True,
        source_running=True,
        target_identity_observed=True,
        writer_inventory_complete=True,
        source_probe_outcome="blocked_by_isolation",
        validation_identity_distinct=True,
        validation_credential_valid=True,
        validation_role_minimal=True,
        validation_read_access=True,
        destination_empty=True,
        isolated=True,
        source_reachable=False,
        api_active=False,
        worker_active=False,
        maintenance_active=False,
        credential_valid=True,
        restore_role_minimal=True,
        mongo_version="8.0.38",
        mongorestore_version="100.20.1",
        source_project="source-project",
        target_project="target-project",
        restore_context_container_id="c" * 64,
        target_network_names=("restore-isolated",),
        source_network_names=("source-app",),
        target_volume_names=("target-project_mongo_data",),
        source_volume_names=("source-project_mongo_data",),
        target_volume_name="target-project_mongo_data",
        target_volume_driver="local",
        target_volume_scope="local",
        restart_policies_disabled=True,
        host_ports_unpublished=True,
        no_writer_containers=True,
        inspector_identity_observed=True,
        inspector_role_minimal=True,
        inspector_census_authenticated=True,
        inspector_census_operation_count=0,
        inspector_credentials_absent_from_writers=True,
        all_identities_provisioned=True,
        restore_list_collections_allowed=True,
        restore_read_denied=True,
        validation_write_denied=True,
    )
    observation = replace(observation, **change)

    class Observer:
        def collect(self, _target):
            return observation

    with pytest.raises((ValueError, RuntimeError)):
        EffectiveRestorePreflightProvider(
            observer=Observer(), allowlist={"target-uuid"}
        ).inspect(target)


def test_restore_preflight_rejects_unallowlisted_target_and_missing_observer():
    from scripts.stage6_operations import EffectiveRestorePreflightProvider

    with pytest.raises((TypeError, ValueError)):
        EffectiveRestorePreflightProvider(observer=None, allowlist=set())


def test_validation_preflight_requires_effective_read_only_identity_and_freshness():
    from scripts.stage6_operations import EffectiveRestoreValidationPreflight

    target = {
        "uri": "mongodb://read_validator:placeholder@restore-host:27017/stage6_restore",
        "restore_uri": "mongodb://restore_user:placeholder@restore-host:27017/stage6_restore",
        "instance_id": "target-uuid",
        "database": "stage6_restore",
    }
    client = object()
    db = SimpleNamespace(name="stage6_restore", client=client)
    observation = {
        "observed_at": datetime.now(timezone.utc),
        "verified": True,
        "simulated": False,
        "instance_id": "target-uuid",
        "database": "stage6_restore",
        "endpoint": "restore-host:27017",
        "authenticated_user": "read_validator",
        "effective_database": "stage6_restore",
        "effective_endpoint": "restore-host:27017",
        "effective_user": "read_validator",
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
        "target_container_id": "a" * 64,
        "source_container_id": "b" * 64,
        "target_network_ids": ["restore-net"],
        "source_network_ids": ["source-net"],
        "source_probe_outcome": "blocked_by_isolation",
    }

    class Observer:
        def collect(self, selected_target, *, db, gridfs_db):
            assert selected_target is target
            assert db is gridfs_db
            return observation

    details = asyncio.run(
        EffectiveRestoreValidationPreflight(observer=Observer()).inspect(
            target, db=db, gridfs_db=db
        )
    )
    assert details["read_only_role"] is True
    assert details["effective_db"] is db
    assert details["effective_gridfs_db"] is db
    assert details["effective_client"] is client

    observation["validation_read_access"] = False
    with pytest.raises(RuntimeError):
        asyncio.run(
            EffectiveRestoreValidationPreflight(observer=Observer()).inspect(
                target, db=db, gridfs_db=db
            )
        )


def test_a4_factory_composes_restore_and_validator_factory_uses_read_only_uri(
    monkeypatch, tmp_path
):
    calls = {}

    class FakeRestoreValidator:
        def __init__(self, **kwargs):
            calls["validator"] = kwargs

    class FakeClient:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

        def __getitem__(self, name):
            calls["database_name"] = name
            return SimpleNamespace(name=name, client=self)

    client = FakeClient()
    factory = _ms3_module(
        monkeypatch,
        "src",
    )
    _ms3_module(monkeypatch, "src.maintenance")
    _ms3_module(
        monkeypatch,
        "src.maintenance.restore_validation",
        RestoredMongoValidator=FakeRestoreValidator,
    )
    operations_module = importlib.import_module("scripts.stage6_operations")
    validation_factory = operations_module.build_restored_mongo_validator_factory(
        validation_uri=(
            "mongodb://read_only@restore-host:27017/"
            "stage6_restore?authSource=stage6_restore"
        ),
        allowlist={"target-uuid"},
        evidence_path=tmp_path / "restore-evidence.json",
        report_path=tmp_path / "validation-report.json",
        preflight=object(),
        operator_lock_path=tmp_path / "shared" / "operator.lock",
        audit_journal_path=tmp_path / "shared" / "audit.jsonl",
        client_factory=lambda *_args, **_kwargs: client,
    )
    target = {
        "uri": "mongodb://restore_writer@restore-host:27017/stage6_restore",
        "instance_id": "target-uuid",
        "database": "stage6_restore",
        "source_instance_id": "source-uuid",
        "backup": "backup-1",
        "backup_sha256": "a" * 64,
        "restore_run_id": "restore-run",
        "restore_lock_path": str(tmp_path / "shared" / "operator.lock"),
        "processing_enabled": False,
    }

    validator = validation_factory(target=target)

    assert isinstance(validator, FakeRestoreValidator)
    selected_target = calls["validator"]["target"]
    assert "read_only@" in selected_target["uri"]
    assert "restore_writer@" not in selected_target["uri"]
    assert target["uri"].startswith("mongodb://restore_writer@")
    assert calls["validator"]["db"].name == "stage6_restore"
    assert calls["validator"]["allowlist"] == {"target-uuid"}
    validation_factory.close_last()
    assert client.closed is True


def test_a4_workflow_factory_calls_ms3_builders_with_required_preflight(
    monkeypatch, tmp_path
):
    from scripts.stage6_operations import BackupRestoreOperations

    calls = {}

    def build_isolated_restore(**kwargs):
        calls["restore_options"] = kwargs
        return "constructed-restore"

    class BackupRestoreWorkflow:
        def __init__(self, **kwargs):
            calls["workflow_options"] = kwargs

    restore_module = ModuleType("src.maintenance.backup_restore")
    restore_module.SubprocessMongoRestoreRunner = lambda: "default-restore-runner"
    runtime_module = ModuleType("src.maintenance.restore_runtime")
    runtime_module.build_isolated_restore = build_isolated_restore
    runtime_module.BackupRestoreWorkflow = BackupRestoreWorkflow
    _ms3_module(monkeypatch, "src")
    _ms3_module(monkeypatch, "src.maintenance")
    monkeypatch.setitem(sys.modules, "src.maintenance.backup_restore", restore_module)
    monkeypatch.setitem(sys.modules, "src.maintenance.restore_runtime", runtime_module)
    admin = importlib.import_module("scripts.stage6_operations")
    preflight, validator_factory = object(), object()

    built = admin.build_backup_restore_workflow(
        backup_root=tmp_path / "backups",
        lock_path=tmp_path / "shared" / "operator.lock",
        evidence_path=tmp_path / "private" / "evidence.json",
        allowlist={"target-uuid"},
        database_allowlist={"stage6_restore"},
        preflight_provider=preflight,
        validator_factory=validator_factory,
    )

    assert isinstance(built, BackupRestoreOperations)
    assert calls["restore_options"]["preflight_provider"] is preflight
    assert calls["restore_options"]["runner"] == "default-restore-runner"
    assert calls["workflow_options"] == {
        "restore": "constructed-restore",
        "validator_factory": validator_factory,
    }
