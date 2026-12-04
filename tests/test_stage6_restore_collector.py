from __future__ import annotations

import ast
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.stage6_b5_lab as stage6_b5_lab_module
import scripts.stage6_restore_collector as collector_module
from scripts.stage6_b5_lab import _load_interrupted_a2_recovery_evidence
from scripts.stage6_restore_collector import (
    DockerRestorePreflightObserver,
    DockerRestoreValidationObserver,
    RestoreLabIdentity,
    classify_currentop,
    authenticated_identity_matches,
)
from scripts.stage6_operations import (
    build_b5_restore_operations,
    build_b5_restore_preflight_provider,
)


def test_restore_user_must_match_the_complete_expected_privilege_profile():
    observer = DockerRestorePreflightObserver(
        identity=RestoreLabIdentity(
            source_project="b5-restore-source",
            target_project="b5-restore-target",
            source_instance_id="source-id",
            target_instance_id="target-id",
            source_database="b5_source",
        )
    )
    expected = observer._expected_privileges("restore", "stage6_restore")
    good = {
        "roles": [{"role": "pdfinfra_restore_v1", "db": "stage6_restore"}],
        "inheritedRoles": [
            {"role": "pdfinfra_restore_v1", "db": "stage6_restore"}
        ],
        "inheritedPrivileges": expected,
    }
    assert observer._user_minimal(good, "restore", "stage6_restore")
    assert not observer._user_minimal(
        {
            **good,
            "inheritedPrivileges": [
                *expected,
                {
                    "resource": {"db": "admin", "collection": ""},
                    "actions": ["dropDatabase"],
                },
            ],
        },
        "restore",
        "stage6_restore",
    )
    assert not observer._user_minimal(
        {
            **good,
            "roles": [{"role": "root", "db": "admin"}],
        },
        "restore",
        "stage6_restore",
    )


def test_collector_rejects_a_target_outside_the_explicit_b5_allowlist():
    calls = []
    observer = DockerRestorePreflightObserver(
        identity=RestoreLabIdentity(
            source_project="b5-restore-source",
            target_project="b5-restore-target",
            source_instance_id="source-id",
            target_instance_id="target-id",
            source_database="b5_source",
        ),
        runner=lambda argv, **kwargs: calls.append(argv),
    )
    target = SimpleNamespace(
        uri="mongodb://restore_user:placeholder@mongo:27017/stage6_restore",
        instance_id="foreign-target",
        source_instance_id="source-id",
        allowlisted_instance_id="foreign-target",
        database="stage6_restore",
        isolated=True,
    )
    with pytest.raises(RuntimeError, match="allowlist"):
        observer.collect(target)
    assert calls == []


def test_collector_does_not_accept_incomplete_or_simulated_docker_results():
    def failed_runner(argv, **_kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="docker unavailable")

    observer = DockerRestorePreflightObserver(
        identity=RestoreLabIdentity(
            source_project="b5-restore-source",
            target_project="b5-restore-target",
            source_instance_id="source-id",
            target_instance_id="target-id",
            source_database="b5_source",
        ),
        runner=failed_runner,
    )
    target = SimpleNamespace(
        uri="mongodb://pdf_mongo_restore:placeholder@mongo:27017/stage6_restore",
        instance_id="target-id",
        source_instance_id="source-id",
        allowlisted_instance_id="target-id",
        database="stage6_restore",
        isolated=True,
    )
    with pytest.raises(RuntimeError, match="live Docker observation failed"):
        observer.collect(target)


def test_inspector_profile_is_exactly_cluster_inprog():
    observer = DockerRestorePreflightObserver(
        identity=RestoreLabIdentity(
            source_project="b5-restore-source",
            target_project="b5-restore-target",
            source_instance_id="source-id",
            target_instance_id="target-id",
            source_database="b5_source",
        )
    )
    expected = observer._expected_privileges("inspector", "admin")
    assert expected == [
        {"resource": {"cluster": True}, "actions": ["inprog"]}
    ]
    good = {
        "roles": [{"role": "pdfinfra_inspector_v1", "db": "admin"}],
        "inheritedRoles": [{"role": "pdfinfra_inspector_v1", "db": "admin"}],
        "inheritedPrivileges": expected,
    }
    assert observer._user_minimal(good, "inspector", "admin")
    assert not observer._user_minimal(
        {
            **good,
            "inheritedPrivileges": [
                {"resource": {"cluster": True}, "actions": ["inprog", "killop"]}
            ],
        },
        "inspector",
        "admin",
    )


def test_b5_factory_wires_the_live_collector_into_the_a4_gate():
    identity = RestoreLabIdentity(
        source_project="b5-restore-source",
        target_project="b5-restore-target",
        source_instance_id="source-id",
        target_instance_id="target-id",
        source_database="b5_source",
    )
    provider = build_b5_restore_preflight_provider(
        identity=identity,
        runner=lambda _argv, **_kwargs: None,
    )
    assert provider.allowlist == frozenset({"target-id"})
    assert not isinstance(provider.observer, DockerRestorePreflightObserver)
    assert callable(provider.observer.collect)


def test_live_probe_source_keeps_credential_values_out_of_source_code():
    source = (
        __import__("pathlib")
        .Path(__file__)
        .with_name("mongo_restore_b5")
        .joinpath("live_probe.py")
        .read_text(encoding="utf-8")
    )
    assert "STAGE6_RESTORE_URI" in source
    assert "STAGE6_VALIDATION_URI" in source
    assert "STAGE6_INSPECTOR_URI" in source
    assert "restore_read_denied" in source
    assert "validation_write_denied" in source
    assert "effectiveUsers" in source
    assert "clientMetadata" in source
    assert "writer_connections_observed" in source
    assert "restore_database" in source
    assert "restore_endpoint" in source
    assert not re.search(r"print\(.*(?:password|mongodb://)", source, re.I)


def test_restore_context_contains_motor_and_the_database_tools_runtime_dependency():
    from pathlib import Path

    dockerfile = (
        Path(__file__)
        .with_name("mongo_restore_b5")
        .joinpath("Dockerfile.context")
        .read_text(encoding="utf-8")
    )
    assert "libgssapi-krb5-2" in dockerfile
    assert "motor==3.7.1" in dockerfile
    assert "mongorestore" in dockerfile
    assert "FROM mongo:8.0.38 AS mongo-tools" in dockerfile


def test_b5_source_and_target_compose_keep_their_resource_topologies_separate():
    from pathlib import Path
    import yaml

    lab = Path(__file__).parent
    source = yaml.safe_load(
        (lab / "mongo_isolation" / "compose.yml").read_text(encoding="utf-8")
    )
    target = yaml.safe_load(
        (lab / "mongo_restore_b5" / "compose.yml").read_text(encoding="utf-8")
    )

    assert set(source["services"]) == {
        "mongo", "writer", "restart_probe", "external", "controller", "offline"
    }
    assert set(source["networks"]) == {"writers", "control", "offline", "external"}
    assert source["services"]["mongo"]["networks"] == ["writers", "control"]
    assert source["services"]["writer"]["networks"] == ["writers"]
    assert source["services"]["restart_probe"]["networks"] == ["writers"]
    assert source["services"]["external"]["networks"] == ["external"]
    assert source["services"]["controller"]["networks"] == ["control"]
    assert source["services"]["offline"]["networks"] == ["offline"]
    assert source["networks"]["offline"]["internal"] is True
    assert source["networks"]["external"]["internal"] is True
    assert source["services"]["writer"]["command"] == [
        "python", "/lab/probe.py", "serve"
    ]
    assert source["services"]["restart_probe"]["command"] == [
        "python", "/lab/probe.py", "serve"
    ]
    assert "STAGE6_OFFLINE_URI" in source["services"]["writer"]["environment"]["MONGO_URI"]
    assert "STAGE6_BACKUP_URI" in source["services"]["offline"]["environment"]["MONGO_URI"]
    from scripts.mongo_network_isolation import build_isolation_target
    import scripts.stage6_b5_lab as lab_module

    isolation_config = lab_module._source_isolation_config()
    assert isolation_config["operation_timeout_seconds"] == 180.0
    inventory = {
        "project": isolation_config["project"],
        "project_directory": isolation_config["project_directory"],
        "compose_file": isolation_config["compose_file"],
        "services": tuple(source["services"]),
        "networks": tuple(source["networks"]),
        "volumes": tuple(source["volumes"]),
    }
    isolation_target = build_isolation_target(
        isolation_config, compose_inventory=inventory
    )
    assert isolation_target.persistent_probe_services == ("writer", "restart_probe")
    assert isolation_target.mongo_auxiliary_volume_mounts == ("/data/configdb",)

    assert set(target["services"]) == {"mongo", "restore_context"}
    assert set(target["networks"]) == {"restore_internal"}
    assert target["networks"]["restore_internal"]["internal"] is True
    assert target["services"]["mongo"]["networks"] == ["restore_internal"]
    assert target["services"]["restore_context"]["networks"] == ["restore_internal"]
    assert "ports" not in target["services"]["mongo"]
    assert 'profiles: ["restore"]' in (
        lab / "mongo_restore_b5" / "compose.yml"
    ).read_text(encoding="utf-8")
    assert "com.pdfinfra.stage6-b5" in (
        lab / "mongo_restore_b5" / "compose.yml"
    ).read_text(encoding="utf-8")
    context = (
        lab / "mongo_restore_b5" / "compose.yml"
    ).read_text(encoding="utf-8").split("restore_context:", 1)[1].split(
        "\nvolumes:", 1
    )[0]
    assert "target: /opt/pdfcrudservice" in context
    assert "target: /b5/backups" in context
    assert "read_only: true" in context
    assert "target: /b5/state" in context
    assert "docker.sock" not in context


def test_b5_provision_supplies_context_interpolation_env_for_both_projects(
    monkeypatch, tmp_path
):
    import scripts.stage6_b5_lab as lab

    calls = []
    monkeypatch.setattr(lab, "prepare", lambda: tmp_path)
    monkeypatch.setattr(
        lab,
        "_compose",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    lab.provision()
    assert calls[0][1]["compose_file"] == lab.SOURCE_COMPOSE
    assert calls[1][1]["compose_file"] == lab.TARGET_COMPOSE
    assert calls[0][1]["extra_env_files"] == (lab.CONTEXT_ENV,)
    assert calls[1][1]["extra_env_files"] == (lab.CONTEXT_ENV,)


def test_b52_local_environments_use_distinct_least_privilege_identities(monkeypatch):
    import scripts.stage6_b5_lab as lab
    from urllib.parse import urlsplit

    source = lab._env_values(source=True)
    target = lab._env_values(source=False)
    source_application = urlsplit(source["STAGE6_OFFLINE_URI"])
    source_backup = urlsplit(source["STAGE6_BACKUP_URI"])
    source_restore = urlsplit(source["STAGE6_RESTORE_URI"])
    source_validation = urlsplit(source["STAGE6_VALIDATION_URI"])
    source_inspector = urlsplit(source["STAGE6_INSPECTOR_URI"])

    assert source_application.username == "pdf_ms3_app"
    assert source_application.path == "/b5_source_data"
    assert source_backup.username == "pdf_mongo_backup"
    assert source_backup.path == source_application.path
    assert source_backup.password != source_application.password
    assert source_restore.username == "pdf_mongo_restore"
    assert source_validation.username == "pdf_mongo_restore_validation"
    assert source_restore.password != source_validation.password
    assert source_inspector.username == "pdf_mongo_inspector"
    assert source_inspector.path == "/admin"
    assert source["STAGE6_OFFLINE_URI"] != target["STAGE6_OFFLINE_URI"]
    assert source["STAGE6_BACKUP_URI"] != target["STAGE6_BACKUP_URI"]
    assert source["STAGE6_BOOTSTRAP_PASSWORD"] != target["STAGE6_BOOTSTRAP_PASSWORD"]


def test_b52_facade_invokes_a2_a3_independently_and_keeps_a4_target_separate(
    monkeypatch, tmp_path
):
    import asyncio
    import scripts.offline_admin as offline_admin
    import scripts.stage6_operations as operations_module
    from scripts.stage6_b5_lab import B52Operations

    calls = []
    offline_config = object()
    backup_config = object()
    controller_settings = object()
    runner = object()
    restore = object()
    target = object()

    async def reconcile(config, **kwargs):
        calls.append(("a2", config, kwargs))
        return "reconciled"

    async def backup(config, **kwargs):
        calls.append(("a3", config, kwargs))
        return "backed-up"

    monkeypatch.setattr(
        offline_admin, "run_offline_reconciliation_administration", reconcile
    )
    monkeypatch.setattr(operations_module, "run_offline_backup_once", backup)
    composed = B52Operations(
        source_config={"project": "b52-source"},
        offline_runtime_config=offline_config,
        controller_settings=controller_settings,
        backup_config=backup_config,
        runner=runner,
        restore=restore,
        target=target,
    )
    present = object()
    approve = object()

    assert asyncio.run(
        composed.reconcile(present=present, approve=approve)
    ) == "reconciled"
    assert asyncio.run(composed.backup_once()) == "backed-up"
    assert composed.restore is restore
    assert composed.target is target
    assert [call[0] for call in calls] == ["a2", "a3"]
    assert calls[0][2]["offline_runtime_config"] is offline_config
    assert calls[1][2]["offline_runtime_config"] is offline_config
    assert calls[1][2]["backup_config"] is backup_config
    assert all("window" not in call[2] for call in calls)


def test_build_b52_operations_binds_restore_to_the_isolated_target_compose(
    monkeypatch, tmp_path
):
    import scripts.stage6_b5_lab as lab
    import scripts.stage6_operations as operations_module

    runtime = tmp_path / "runtime"
    (runtime / "bin").mkdir(parents=True)
    (runtime / "bin" / "python").write_text("", encoding="ascii")
    privileged_nsenter = tmp_path / "nsenter-authorized"
    privileged_nsenter.write_text("", encoding="ascii")
    state = tmp_path / "state"
    state.mkdir()
    (state / "target.env").write_text(
        "STAGE6_RESTORE_URI=mongodb://pdf_mongo_restore:local@mongo:27017/stage6_restore?authSource=stage6_restore\n"
        "STAGE6_VALIDATION_URI=mongodb://pdf_mongo_restore_validation:local2@mongo:27017/stage6_restore?authSource=stage6_restore\n",
        encoding="utf-8",
    )
    (state / "source.env").write_text(
        "STAGE6_INSPECTOR_URI=mongodb://pdf_mongo_inspector:local3@mongo:27017/admin?authSource=admin\n",
        encoding="utf-8",
    )
    calls = []
    restore_kwargs = {}
    target = object()

    def compose(project, _env_file, *args, **kwargs):
        calls.append((project, args, kwargs))
        return "a" * 64 if args[-1] == "mongo" else "c" * 64

    def build_restore(**kwargs):
        restore_kwargs.update(kwargs)
        return object()

    monkeypatch.setattr(lab, "_bind_dedicated_docker_host", lambda: None)
    monkeypatch.setattr(lab, "MS3_RUNTIME", runtime)
    monkeypatch.setattr(lab, "PRIVILEGED_NSENTER", privileged_nsenter)
    monkeypatch.setattr(lab, "STATE", state)
    monkeypatch.setattr(lab, "CONTEXT_ENV", tmp_path / "context.env")
    monkeypatch.setattr(lab, "_compose", compose)
    backup_config = SimpleNamespace(
        request=SimpleNamespace(uri="mongodb://backup:secret@mongo:27017/lab")
    )
    monkeypatch.setattr(
        lab, "_b52_runtime_configuration", lambda: (1, 2, backup_config)
    )
    monkeypatch.setattr(lab, "build_b52_target", lambda: target)
    monkeypatch.setattr(operations_module, "build_b5_restore_operations", build_restore)

    built = lab.build_b52_operations()

    assert built.target is target
    assert built.backup_config is backup_config
    assert built.restore is not None
    assert len(calls) == 2
    assert all(call[2]["compose_file"] == lab.TARGET_COMPOSE for call in calls)
    assert restore_kwargs["network_name"] == f"{lab.TARGET_PROJECT}_restore_internal"
    assert restore_kwargs["backup_root"] == lab.BACKUP_INPUT
    assert restore_kwargs["expected_backup_database"] == "b5_source_data"
    assert restore_kwargs["docker"] == lab.DOCKER
    assert restore_kwargs["docker_socket"] == str(lab.DOCKER_SOCKET)


def test_b52_runtime_configs_bind_app_and_backup_to_one_source_without_window_reuse(
    monkeypatch, tmp_path
):
    import importlib
    import scripts.stage6_b5_lab as lab
    from types import SimpleNamespace

    source = tmp_path / "ms3"
    source.mkdir()
    env = {
        "STAGE6_OFFLINE_URI": (
            "mongodb://pdf_ms3_app:app%40local@mongo:27017/b5_source_data"
            "?authSource=b5_source_data&directConnection=true"
        ),
        "STAGE6_BACKUP_URI": (
            "mongodb://pdf_mongo_backup:backup%40local@mongo:27017/b5_source_data"
            "?authSource=b5_source_data&directConnection=true"
        ),
    }
    built = {}

    class OfflineRuntimeConfig:
        def __init__(self, **kwargs):
            vars(self).update(kwargs)
            built["offline"] = self

    class OfflineSettings:
        def __init__(self, **kwargs):
            vars(self).update(kwargs)
            built["offline_settings"] = self

    class BackupRuntimeConfig:
        def __init__(self, **kwargs):
            vars(self).update(kwargs)
            built["backup"] = self

    class DumpRequest:
        def __init__(self, **kwargs):
            vars(self).update(kwargs)

    modules = {
        "src.maintenance.maintenance_config": SimpleNamespace(
            MaintenanceSettings=lambda: SimpleNamespace(
                offline_total_timeout_seconds=900.0
            )
        ),
        "src.maintenance.offline_maintenance": SimpleNamespace(
            OfflineSettings=OfflineSettings
        ),
        "src.maintenance.offline_runtime": SimpleNamespace(
            OfflineRuntimeConfig=OfflineRuntimeConfig
        ),
        "src.maintenance.backup_runtime": SimpleNamespace(
            BackupRuntimeConfig=BackupRuntimeConfig
        ),
        "src.maintenance.backup_dump": SimpleNamespace(DumpRequest=DumpRequest),
    }
    original_import = importlib.import_module
    def import_module(name, package=None):
        if name in modules:
            return modules[name]
        return original_import(name, package)

    monkeypatch.setattr(importlib, "import_module", import_module)
    monkeypatch.setattr(lab, "MS3_SOURCE", source)
    monkeypatch.setattr(lab, "STATE", tmp_path / "state")
    backup_input = tmp_path / "backup-input"
    monkeypatch.setattr(lab, "BACKUP_INPUT", backup_input)
    monkeypatch.setattr(lab, "_read_env", lambda _path: env)

    offline, settings, backup = lab._b52_runtime_configuration()

    assert settings.operation_timeout_seconds == 240.0
    assert settings.total_timeout_seconds == 900.0
    assert offline.mongo_username == "pdf_ms3_app"
    assert offline.mongo_password == "app@local"
    assert offline.database_name == "b5_source_data"
    assert offline.auth_source == "b5_source_data"
    assert backup.request.uri == env["STAGE6_BACKUP_URI"]
    assert backup.request.database == "b5_source_data"
    assert backup.request.collections == ("processed_pdfs", "fs.files", "fs.chunks")
    assert backup.destination_directory == backup_input
    assert backup.temporary_directory == tmp_path / "state" / "private-tmp"
    assert offline.lock_path == backup.lock_path
    assert offline.journal_path == backup.journal_path
    assert not hasattr(offline, "window")
    assert not hasattr(backup, "window")


def test_prepare_runtime_uses_the_restricted_stage6_nsenter_helper(
    monkeypatch, tmp_path
):
    import grp
    import stat
    import subprocess
    import scripts.stage6_b5_lab as lab
    from pathlib import Path
    from types import SimpleNamespace

    tools = tmp_path / "tools"
    helper = tmp_path / "stage6-nsenter"
    helper.write_text("#!/bin/sh\nexit 64\n", encoding="ascii")
    wrapper = tmp_path / "nsenter-authorized"
    source = tmp_path / "ms3"
    source.mkdir()

    monkeypatch.setattr(lab, "TOOLS", tools)
    monkeypatch.setattr(lab, "PRIVILEGED_NSENTER", wrapper)
    monkeypatch.setattr(lab, "PRIVILEGED_NSENTER_HELPER", helper)
    monkeypatch.setattr(lab, "MS3_SOURCE", source)
    monkeypatch.setattr(lab, "MS3_RUNTIME", tmp_path / "runtime")
    monkeypatch.setattr(lab, "DOCKER_SOCKET", tmp_path / "docker.sock")
    monkeypatch.setattr(lab.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(lab.os, "getuid", lambda: 1000)
    monkeypatch.setattr(lab.os, "getgid", lambda: 1000)
    monkeypatch.setattr(grp, "getgrnam", lambda _name: SimpleNamespace(gr_gid=108))
    monkeypatch.setattr(
        lab.shutil,
        "which",
        lambda name: {
            "uv": "/usr/bin/uv",
            "nsenter": "/usr/bin/nsenter",
            "setpriv": "/usr/bin/setpriv",
            "sudo": "/usr/bin/sudo",
        }.get(name),
    )
    original_stat = Path.stat

    def fake_stat(path, *args, **kwargs):
        if path == lab.DOCKER_SOCKET:
            return SimpleNamespace(
            st_mode=stat.S_IFSOCK | 0o660,
            st_uid=0,
            st_gid=108,
            )
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fake_stat)
    monkeypatch.setattr(lab, "_run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0),
    )

    assert lab.prepare_runtime() == tmp_path / "runtime" / "bin" / "python"
    assert wrapper.read_text(encoding="utf-8") == (
        "#!/bin/sh\n"
        f"exec /usr/bin/sudo -n {helper} \"$@\"\n"
    )
    assert stat.S_IMODE(wrapper.stat().st_mode) == 0o700


def test_a2_topology_restore_gate_requires_closed_clean_journal_and_released_lock(
    tmp_path,
):
    from types import SimpleNamespace
    from scripts.stage6_b5_lab import _validate_a2_topology_restore_gate

    result = SimpleNamespace(
        to_dict=lambda: {
            "inventory": {
                "report_id": "report-1",
                "items": [
                    {"classification": "complete_recoverable"},
                ],
            },
            "actions": [
                {
                    "candidate_id": "candidate-1",
                    "action": "associate_complete",
                    "outcome": "associated",
                }
            ],
            "decisions": [{"outcome": "approved"}],
        }
    )
    journal_path = tmp_path / "offline.journal.jsonl"
    lock_path = tmp_path / "offline.lock"
    lock_path.write_bytes(b"released")
    run_records = [
        {"run_id": "run-1", "event": "run_started"},
        {"run_id": "run-1", "event": "offline_window_opened"},
        {
            "run_id": "run-1",
            "event": "offline_inventory_completed",
            "report_id": "report-1",
        },
        {
            "run_id": "run-1",
            "event": "candidate_approval_granted",
            "report_id": "report-1",
            "candidate_id": "candidate-1",
            "action": "associate_complete",
        },
        {"run_id": "run-1", "event": "offline_window_closed"},
    ]

    assert _validate_a2_topology_restore_gate(
        result,
        journal_path=journal_path,
        lock_path=lock_path,
        read_journal=lambda _path: run_records,
        read_lock_state=lambda content: (
            {"state": "released"} if content == b"released" else None
        ),
    ) == ("report-1", "run-1")

    for invalid_records in (
        [*run_records[:-1], {"run_id": "run-1", "event": "offline_window_revoked"}],
        [*run_records, {"run_id": "run-1", "event": "candidate_action_result", "outcome": "ambiguous"}],
        [*run_records, {"run_id": "run-1", "event": "run_aborted"}],
    ):
        with pytest.raises(RuntimeError, match="refusing topology restoration"):
            _validate_a2_topology_restore_gate(
                result,
                journal_path=journal_path,
                lock_path=lock_path,
                read_journal=lambda _path, records=invalid_records: records,
                read_lock_state=lambda _content: {"state": "released"},
            )

    with pytest.raises(RuntimeError, match="lock is not released"):
        _validate_a2_topology_restore_gate(
            result,
            journal_path=journal_path,
            lock_path=lock_path,
            read_journal=lambda _path: run_records,
            read_lock_state=lambda _content: {"state": "recovery_required"},
        )


def test_a2_topology_restore_gate_finds_report_run_before_safe_preflight_abort(
    tmp_path,
):
    from types import SimpleNamespace
    from scripts.stage6_b5_lab import _validate_a2_topology_restore_gate

    result = SimpleNamespace(
        to_dict=lambda: {
            "inventory": {"report_id": "report-a2", "items": []},
            "actions": [],
            "decisions": [],
        }
    )
    journal_path = tmp_path / "offline.journal.jsonl"
    lock_path = tmp_path / "offline.lock"
    lock_path.write_bytes(b"released")
    records = [
        {"run_id": "a2-run", "event": "run_started"},
        {"run_id": "a2-run", "event": "offline_window_opened"},
        {
            "run_id": "a2-run",
            "event": "offline_inventory_completed",
            "report_id": "report-a2",
        },
        {"run_id": "a2-run", "event": "offline_window_closed"},
        {
            "run_id": "a3-run",
            "event": "run_started",
            "phase": "preflight",
        },
        {
            "run_id": "a3-run",
            "event": "operation_started",
            "operation": "validate_preconditions",
            "phase": "preflight",
        },
        {
            "run_id": "a3-run",
            "event": "operation_outcome_ambiguous",
            "operation": "validate_preconditions",
            "phase": "preflight",
            "error_type": "IsolationError",
        },
        {
            "run_id": "a3-run",
            "event": "run_aborted",
            "phase": "aborted",
            "safe_to_mutate": False,
        },
    ]

    assert _validate_a2_topology_restore_gate(
        result,
        journal_path=journal_path,
        lock_path=lock_path,
        read_journal=lambda _path: records,
        read_lock_state=lambda _content: {"state": "released"},
    ) == ("report-a2", "a2-run")

    unsafe_suffixes = (
        [
            *records[:-1],
            {
                "run_id": "a3-run",
                "event": "operation_started",
                "operation": "create_backup",
                "phase": "backup",
            },
            records[-1],
        ],
        [
            *records[:-1],
            {
                "run_id": "a3-run",
                "event": "operation_completed",
                "operation": "mutate_source",
                "phase": "preflight",
            },
            records[-1],
        ],
        [
            *records[:-1],
            {
                **records[-1],
                "safe_to_mutate": True,
            },
        ],
        records[:-1],
    )
    for invalid_records in unsafe_suffixes:
        with pytest.raises(RuntimeError, match="refusing topology restoration"):
            _validate_a2_topology_restore_gate(
                result,
                journal_path=journal_path,
                lock_path=lock_path,
                read_journal=lambda _path, value=invalid_records: value,
                read_lock_state=lambda _content: {"state": "released"},
            )


def test_a2_topology_restore_gate_preserves_published_failed_a3_artifact(
    tmp_path,
):
    from types import SimpleNamespace
    from scripts.stage6_b5_lab import _validate_a2_topology_restore_gate

    result = SimpleNamespace(
        to_dict=lambda: {
            "inventory": {"report_id": "report-a2", "items": []},
            "actions": [],
            "decisions": [],
        }
    )
    journal_path = tmp_path / "offline.journal.jsonl"
    lock_path = tmp_path / "offline.lock"
    lock_path.write_bytes(b"released")
    backup_dir = tmp_path / "backup-input"
    temporary_dir = tmp_path / "private-tmp"
    backup_dir.mkdir()
    temporary_dir.mkdir()
    failed_artifact = backup_dir / "backup-failed-a3"
    failed_artifact.mkdir()
    archive_bytes = b"published-but-not-approved"
    archive_sha256 = hashlib.sha256(archive_bytes).hexdigest()
    (failed_artifact / "archive.archive").write_bytes(archive_bytes)
    manifest_bytes = json.dumps(
        {
            "run_id": "a3-failed",
            "database": "b5_source_data",
            "sha256": archive_sha256,
            "size_bytes": len(archive_bytes),
        }
    ).encode()
    (failed_artifact / "manifest.json").write_bytes(manifest_bytes)
    successful_artifact = backup_dir / "backup-successful-a3"
    successful_artifact.mkdir()
    successful_archive = b"new-successful-a3"
    successful_sha256 = hashlib.sha256(successful_archive).hexdigest()
    (successful_artifact / "archive.archive").write_bytes(successful_archive)
    successful_manifest_bytes = json.dumps(
        {
            "run_id": "a3-successful",
            "database": "b5_source_data",
            "sha256": successful_sha256,
            "size_bytes": len(successful_archive),
        }
    ).encode()
    (successful_artifact / "manifest.json").write_bytes(successful_manifest_bytes)
    a2 = [
        {"run_id": "a2-run", "event": "run_started"},
        {"run_id": "a2-run", "event": "offline_window_opened"},
        {
            "run_id": "a2-run",
            "event": "offline_inventory_completed",
            "report_id": "report-a2",
        },
        {"run_id": "a2-run", "event": "offline_window_closed"},
    ]
    aborted_a3 = [
        {"run_id": "a3-preflight", "event": "run_started", "phase": "preflight"},
        {
            "run_id": "a3-preflight",
            "event": "operation_started",
            "operation": "validate_preconditions",
            "phase": "preflight",
        },
        {
            "run_id": "a3-preflight",
            "event": "operation_outcome_ambiguous",
            "operation": "validate_preconditions",
            "phase": "preflight",
            "error_type": "IsolationError",
        },
        {
            "run_id": "a3-preflight",
            "event": "run_aborted",
            "phase": "aborted",
            "safe_to_mutate": False,
        },
    ]
    a3_operations = (
        ("validate_preconditions", "preflight"),
        ("preflight", "preflight"),
        ("validate_preconditions", "network_quarantined"),
        ("quarantine_network", "network_quarantined"),
        ("validate_preconditions", "network_quarantined"),
        ("control_restarts", "network_quarantined"),
        ("validate_preconditions", "writers_drained"),
        ("drain_writers", "writers_drained"),
        ("validate_preconditions", "mongo_recovered"),
        ("recover_mongo", "mongo_recovered"),
        ("validate_preconditions", "mongo_recovered"),
        ("wait_mongo_ready", "mongo_recovered"),
        ("validate_preconditions", "mongo_recovered"),
        ("probe_offline_allowed", "mongo_recovered"),
        ("validate_preconditions", "mongo_recovered"),
        ("probe_writer_denied", "mongo_recovered"),
        ("validate_preconditions", "mongo_recovered"),
        ("inspect_connections", "mongo_recovered"),
    )
    failed_a3 = [
        {
            "run_id": "a3-failed",
            "event": "run_started",
            "phase": "preflight",
        }
    ]
    for operation, phase in a3_operations:
        failed_a3.extend(
            (
                {
                    "run_id": "a3-failed",
                    "event": "operation_started",
                    "operation": operation,
                    "phase": phase,
                },
                {
                    "run_id": "a3-failed",
                    "event": "operation_completed",
                    "operation": operation,
                    "phase": phase,
                    "verified": True,
                    "simulated": False,
                },
            )
        )
        if (operation, phase) in (
            ("control_restarts", "network_quarantined"),
            ("drain_writers", "writers_drained"),
            ("wait_mongo_ready", "mongo_recovered"),
        ):
            failed_a3.append(
                {
                    "run_id": "a3-failed",
                    "event": "phase_completed",
                    "phase": phase,
                }
            )
    failed_a3.extend(
        (
            {
                "run_id": "a3-failed",
                "event": "offline_window_opened",
                "phase": "reconcile",
            },
            {
                "run_id": "a3-failed",
                "event": "backup_run_started",
                "phase": "backup",
            },
            {
                "run_id": "a3-failed",
                "event": "backup_dump_started",
                "phase": "backup",
                "database": "b5_source_data",
            },
            {
                "run_id": "a3-failed",
                "event": "backup_dump_completed",
                "phase": "backup",
                "database": "b5_source_data",
                "bytes_written": len(archive_bytes),
            },
            {
                "run_id": "a3-failed",
                "event": "backup_run_failed",
                "phase": "backup",
                "exception_type": "ValueError",
            },
            {
                "run_id": "a3-failed",
                "event": "offline_window_closed",
                "phase": "reconcile",
            },
        )
    )
    previous_destination_failure = [
        {
            **record,
            "run_id": "a3-previous-destination-failure",
            **(
                {"exception_type": "FileNotFoundError"}
                if record.get("event") == "backup_run_failed"
                else {}
            ),
        }
        for record in failed_a3
        if record.get("event")
        not in {"backup_dump_started", "backup_dump_completed"}
    ]
    successful_a3 = []
    for record in failed_a3:
        successful_record = {**record, "run_id": "a3-successful"}
        if record.get("event") == "backup_run_failed":
            successful_record.pop("exception_type", None)
            successful_record.update(
                event="backup_run_completed",
                backup=successful_artifact.name,
            )
        elif record.get("event") == "backup_dump_completed":
            successful_record["bytes_written"] = len(successful_archive)
        successful_a3.append(successful_record)
    records = [
        *a2,
        *aborted_a3,
        *previous_destination_failure,
        *failed_a3,
        *successful_a3,
    ]
    kwargs = {
        "journal_path": journal_path,
        "lock_path": lock_path,
        "read_journal": lambda _path: records,
        "read_lock_state": lambda _content: {"state": "released"},
        "backup_storage_paths": (backup_dir, temporary_dir),
        "preserved_failed_backup": (
            failed_artifact,
            "a3-failed",
            archive_sha256,
            hashlib.sha256(manifest_bytes).hexdigest(),
        ),
        "preserved_successful_backup": (
            successful_artifact,
            "a3-successful",
            successful_sha256,
            hashlib.sha256(successful_manifest_bytes).hexdigest(),
        ),
    }

    assert _validate_a2_topology_restore_gate(result, **kwargs) == (
        "report-a2",
        "a2-run",
    )

    unsafe_records = (
        [*records[:-2], {**records[-2], "exception_type": "RuntimeError"}, records[-1]],
        [*records[:-2], {**records[-2], "event": "backup_run_failed"}, records[-1]],
        [*records[:-1], {**records[-1], "event": "run_aborted"}],
        [*records, {"run_id": "a3-failed", "event": "backup_dump_completed"}],
    )
    for invalid_records in unsafe_records:
        bad_kwargs = {
            **kwargs,
            "read_journal": lambda _path, value=invalid_records: value,
        }
        with pytest.raises(RuntimeError, match="refusing topology restoration"):
            _validate_a2_topology_restore_gate(result, **bad_kwargs)

    partial_archive = backup_dir / "partial.archive"
    partial_archive.write_bytes(b"partial")
    with pytest.raises(RuntimeError, match="refusing topology restoration"):
        _validate_a2_topology_restore_gate(result, **kwargs)


def test_b5_preflight_provider_preserves_post_restore_emptiness_for_ms3_gate(
    monkeypatch,
):
    calls = []

    class FakeCollector:
        def __init__(self, **_kwargs):
            pass

        def collect(self, target, *, require_empty=True):
            calls.append((target, require_empty))
            return SimpleNamespace(destination_empty=False)

    monkeypatch.setattr(
        collector_module, "DockerRestorePreflightObserver", FakeCollector
    )
    provider = build_b5_restore_preflight_provider(
        identity=SimpleNamespace(target_instance_id="b5-target")
    )
    target = object()
    result = provider.observer.collect(target)
    assert result.destination_empty is False
    assert calls == [(target, False)]


def test_b52_composition_uses_published_ms3_interfaces_and_shared_paths(
    monkeypatch, tmp_path
):
    import importlib
    source = tmp_path / "ms3"
    source.mkdir()
    (source / ".source-revision").write_text("revision-1\n", encoding="ascii")
    (source / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    python = tmp_path / "python"
    python.write_text("", encoding="ascii")
    calls = {}

    class FakeRestoreContext:
        def __init__(self, **kwargs):
            calls["context"] = kwargs

        def inspect(self):
            return {"target_ip": "192.168.5.3"}

    class FakeRestoreRunner:
        def __init__(self, context, **kwargs):
            calls["restore_runner_instance"] = self
            calls["restore_runner"] = (context, kwargs)

    class FakeValidationFactory:
        def __init__(self, context, **kwargs):
            calls["validation_factory"] = (context, kwargs)

    class FakeRuntime:
        RestoreContextValidationFactory = FakeValidationFactory

        @staticmethod
        def build_isolated_restore(**kwargs):
            calls["restore"] = kwargs
            return SimpleNamespace(**kwargs)

        @staticmethod
        def BackupRestoreWorkflow(**kwargs):
            calls["workflow"] = kwargs
            return SimpleNamespace(**kwargs)

    modules = {
        "src.maintenance.restore_context": SimpleNamespace(
            RestoreContext=FakeRestoreContext
        ),
        "src.maintenance.backup_restore": SimpleNamespace(
            DockerExecMongoRestoreRunner=FakeRestoreRunner
        ),
        "src.maintenance.restore_runtime": FakeRuntime,
    }
    original_import_module = importlib.import_module

    def import_module(name, package=None):
        if name in modules:
            return modules[name]
        return original_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", import_module)
    identity = RestoreLabIdentity(
        source_project="b5-source",
        target_project="b5-target",
        source_instance_id="source-id",
        target_instance_id="target-id",
        source_database="source-db",
    )
    result = build_b5_restore_operations(
        identity=identity,
        ms3_source=source,
        ms3_revision="revision-1",
        context_container_id="c" * 64,
        mongo_container_id="m" * 64,
        network_name="b5-target_default",
        restore_uri="mongodb://restore:secret@mongo:27017/stage6_restore",
        validation_uri=(
            "mongodb://validator:secret2@mongo:27017/stage6_restore?authSource=stage6_restore"
        ),
        backup_root="/private/backup",
        lock_path="/private/state/restore.lock",
        evidence_path="/private/state/restore-evidence.json",
        report_path="/private/state/validation-report.json",
        audit_journal_path="/private/state/validation-audit.jsonl",
        python=python,
        operator_uid=1000,
        operator_gid=1000,
    )
    assert calls["context"]["network"] == "b5-target_default"
    assert calls["restore_runner"][1] == {
        "image": "mongo:8.0.38",
        "docker": "/snap/bin/docker",
    }
    assert calls["restore"]["backup_root"] == "/private/backup"
    assert calls["restore"]["runner"] is calls["restore_runner_instance"]
    factory = calls["validation_factory"][1]
    assert factory["read_only_uri"].startswith(
        "mongodb://validator:secret2@192.168.5.3:27017/"
    )
    assert factory["operator_lock_path"] == "/private/state/restore.lock"
    assert factory["evidence_path"] == "/private/state/restore-evidence.json"
    assert factory["report_path"] == "/private/state/validation-report.json"
    assert factory["audit_journal_path"] == "/private/state/validation-audit.jsonl"
    assert factory["read_only_role"] == "pdfinfra_restore_validation_v1"
    assert result.restore.backup_root == "/private/backup"
    assert result.restore.runner is calls["restore_runner_instance"]


def test_currentop_classification_uses_effective_identities_and_contexts():
    census = {
        "ok": 1,
        "inprog": [
            {
                "effectiveUsers": [{"user": "pdf_ms3_app", "db": "pdf_database_dev"}],
                "clientMetadata": {"application": {"name": "pdfcrudservice"}},
                "op": "query",
                "active": True,
            },
            {
                "effectiveUsers": [{"user": "pdf_async_processing", "db": "admin"}],
                "clientMetadata": {"application": {"name": "pdf-worker"}},
                "op": "insert",
                "active": True,
            },
            {
                "effectiveUsers": [{"user": "pdf_mongo_backup", "db": "pdf_database_dev"}],
                "clientMetadata": {"application": {"name": "mongodump"}},
                "op": "command",
                "active": True,
            },
            {
                "effectiveUsers": [{"user": "pdf_mongo_inspector", "db": "admin"}],
                "clientMetadata": {"application": {"name": "b5-preflight-inspector"}},
                "op": "command",
                "active": True,
            },
        ],
    }
    result = classify_currentop(
        census,
        identities={
            ("pdf_ms3_app", "pdf_database_dev"): "api",
            ("pdf_async_processing", "admin"): "worker",
            ("pdf_mongo_backup", "pdf_database_dev"): "maintenance",
            ("pdf_mongo_restore", "stage6_restore"): "maintenance",
            ("pdf_mongo_inspector", "admin"): "inspector",
            ("pdf_mongo_restore_validation", "stage6_restore"): "validator",
        },
    )
    assert result["api_active"] is True
    assert result["worker_active"] is True
    assert result["maintenance_active"] is True
    assert result["writer_connections_observed"] == 3
    assert result["inspector_credentials_absent_from_writers"] is True


def test_currentop_distinguishes_worker_using_same_least_privilege_app_identity():
    application = ("pdf_ms3_app", "pdf_database_dev")
    result = classify_currentop(
        {
            "ok": 1,
            "inprog": [
                {
                    "effectiveUsers": [{"user": application[0], "db": application[1]}],
                    "clientMetadata": {"application": {"name": "pdfcrudservice"}},
                    "op": "query",
                    "active": True,
                },
                {
                    "effectiveUsers": [{"user": application[0], "db": application[1]}],
                    "clientMetadata": {"application": {"name": "pdf-worker"}},
                    "op": "query",
                    "active": True,
                },
            ],
        },
        identities={application: "api"},
    )

    assert result["api_active"] is True
    assert result["worker_active"] is True
    assert result["writer_connections_observed"] == 2


def test_empty_currentop_is_not_proof_inspector_credentials_are_absent_from_writers():
    result = classify_currentop(
        {"ok": 1, "inprog": []},
        identities={("pdf_mongo_inspector", "admin"): "inspector"},
    )
    assert result["api_active"] is False
    assert result["worker_active"] is False
    assert result["maintenance_active"] is False
    assert result["no_writer_connections_observed"] is True
    assert result["inspector_credentials_absent_from_writers"] is False


@pytest.mark.parametrize(
    "census",
    [
        {"ok": 1},
        {"ok": 0, "inprog": []},
        {"ok": 1, "inprog": [{"op": "query", "client": "10.0.0.2"}]},
    ],
)
def test_currentop_rejects_incomplete_or_ambiguous_census(census):
    with pytest.raises(ValueError):
        classify_currentop(
            census,
            identities={("pdf_mongo_inspector", "admin"): "inspector"},
        )


def test_live_probe_currentop_classifier_ignores_only_described_server_threads():
    import ast
    from pathlib import Path

    source = (
        Path(__file__)
        .with_name("mongo_restore_b5")
        .joinpath("live_probe.py")
        .read_text(encoding="utf-8")
    )
    module = ast.parse(source)
    function = next(
        node
        for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "classify_currentop"
    )
    namespace = {}
    exec(compile(ast.Module(body=[function], type_ignores=[]), "<live_probe>", "exec"), namespace)
    classify = namespace["classify_currentop"]
    result = classify(
        {
            "ok": 1,
            "inprog": [
                {"client": None, "desc": "LogicalSessionCacheReap"},
                {
                    "client": "172.31.0.2:51000",
                    "desc": "conn1",
                    "effectiveUsers": [{"user": "pdf_mongo_inspector", "db": "admin"}],
                    "clientMetadata": {
                        "application": {"name": "b5-preflight-inspector"}
                    },
                    "op": "command",
                    "active": True,
                },
            ],
        },
        {("pdf_mongo_inspector", "admin"): "inspector"},
        context_ip="172.31.0.2",
    )
    assert result["operation_count"] == 2
    assert result["no_writer_connections_observed"] is True
    with pytest.raises(RuntimeError):
        classify(
            {"ok": 1, "inprog": [{"client": None}]},
            {("pdf_mongo_inspector", "admin"): "inspector"},
            context_ip="172.31.0.2",
        )


def test_live_probe_classifies_worker_by_application_name_with_shared_app_role():
    source = (
        Path(__file__)
        .with_name("mongo_restore_b5")
        .joinpath("live_probe.py")
        .read_text(encoding="utf-8")
    )
    module = ast.parse(source)
    function = next(
        node
        for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "classify_currentop"
    )
    namespace = {}
    exec(compile(ast.Module(body=[function], type_ignores=[]), "<live_probe>", "exec"), namespace)
    result = namespace["classify_currentop"](
        {
            "ok": 1,
            "inprog": [
                {
                    "client": "172.31.0.2:51000",
                    "effectiveUsers": [{"user": "pdf_ms3_app", "db": "pdf_database_dev"}],
                    "clientMetadata": {"application": {"name": "pdf-worker"}},
                    "op": "query",
                    "active": True,
                }
            ],
        },
        {("pdf_ms3_app", "pdf_database_dev"): "api"},
        context_ip="172.31.0.2",
    )

    assert result["api_active"] is False
    assert result["worker_active"] is True
    assert result["writer_connections_observed"] == 1


def test_authenticated_identity_must_match_user_database_and_effective_endpoint():
    status = {
        "authInfo": {
            "authenticatedUsers": [{"user": "pdf_mongo_restore", "db": "stage6_restore"}]
        }
    }
    assert authenticated_identity_matches(
        status,
        client_address=("172.31.0.2", 27017),
        expected_user="pdf_mongo_restore",
        expected_database="stage6_restore",
        expected_port=27017,
        resolved_endpoint_addresses={"172.31.0.2"},
    )
    assert not authenticated_identity_matches(
        status,
        client_address=("172.31.0.2", 27017),
        expected_user="pdf_mongo_restore",
        expected_database="admin",
        expected_port=27017,
        resolved_endpoint_addresses={"172.31.0.2"},
    )
    assert not authenticated_identity_matches(
        status,
        client_address=("172.31.0.99", 27017),
        expected_user="pdf_mongo_restore",
        expected_database="stage6_restore",
        expected_port=27017,
        resolved_endpoint_addresses={"172.31.0.2"},
    )


def test_mongo_healthcheck_does_not_pass_password_as_a_process_argument():
    from pathlib import Path

    compose = (
        Path(__file__)
        .with_name("mongo_restore_b5")
        .joinpath("compose.yml")
        .read_text(encoding="utf-8")
    )
    healthcheck = compose.split("healthcheck:", 1)[1].split("restore_context:", 1)[0]
    assert "--password" not in healthcheck
    assert "MONGO_INITDB_ROOT_PASSWORD" in healthcheck


def test_post_restore_observer_accepts_a_populated_database_and_binds_effective_motor():
    import asyncio

    import scripts.stage6_restore_collector as collector_module

    identity = RestoreLabIdentity(
        source_project="b5-restore-source",
        target_project="b5-restore-target",
        source_instance_id="source-id",
        target_instance_id="target-id",
        source_database="b5_source",
    )
    observation = SimpleNamespace(
        verified=True,
        simulated=False,
        observed_at=datetime.now(timezone.utc),
        instance_id="target-id",
        database="stage6_restore",
        endpoint="mongo:27017",
        authenticated_user="pdf_mongo_restore",
        validation_authenticated_user="pdf_mongo_restore_validation",
        target_container_id="a" * 64,
        source_container_id="b" * 64,
        target_network_ids=("restore-net",),
        source_network_ids=("source-net",),
        target_running=True,
        source_running=True,
        target_identity_observed=True,
        writer_inventory_complete=True,
        source_probe_outcome="blocked_by_isolation",
        validation_identity_distinct=True,
        validation_credential_valid=True,
        validation_role_minimal=True,
        validation_read_access=True,
        destination_empty=False,
        isolated=True,
        source_reachable=False,
        api_active=False,
        worker_active=False,
        maintenance_active=False,
    )

    class ExistingCollector:
        def __init__(self, identity):
            self.identity = identity

        def collect(self, target, *, require_empty=True):
            assert target.database == "stage6_restore"
            assert require_empty is False
            return observation

    class Admin:
        async def command(self, _command):
            return {
                "authInfo": {
                    "authenticatedUsers": [
                        {
                            "user": "pdf_mongo_restore_validation",
                            "db": "stage6_restore",
                        }
                    ]
                }
            }

    client = SimpleNamespace(address=("172.31.0.9", 27017), admin=Admin())
    db = SimpleNamespace(name="stage6_restore", client=client)
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        collector_module.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("172.31.0.9", 27017))],
    )
    target = {
        "uri": "mongodb://pdf_mongo_restore_validation:secret@mongo:27017/stage6_restore",
        "restore_uri": "mongodb://pdf_mongo_restore:secret@mongo:27017/stage6_restore",
        "instance_id": "target-id",
        "source_instance_id": "source-id",
        "database": "stage6_restore",
        "backup": "backup.archive",
        "backup_sha256": "a" * 64,
        "restore_run_id": "restore-run",
        "restore_lock_path": "/var/lock/restore.lock",
        "processing_enabled": False,
    }
    try:
        observer = DockerRestoreValidationObserver(ExistingCollector(identity))
        adapted = asyncio.run(observer.collect(target, db=db, gridfs_db=db))
        from scripts.stage6_operations import EffectiveRestoreValidationPreflight

        result = asyncio.run(
            EffectiveRestoreValidationPreflight(
                observer=observer
            ).inspect(
                target, db=db, gridfs_db=db
            )
        )
    finally:
        monkeypatch.undo()
    assert adapted["destination_empty"] is False
    assert adapted["restored_data_present"] is True
    assert result["read_only_role"] is True
    assert result["recovery_pending"] is False
    assert result["effective_db"] is db
    assert result["effective_gridfs_db"] is db
    assert result["effective_client"] is client


@pytest.mark.parametrize(
    ("age_seconds", "authenticated_user"),
    [(0, "unexpected"), (31, "pdf_mongo_restore_validation")],
)
def test_post_restore_observer_rejects_wrong_effective_identity_or_stale_base_evidence(
    age_seconds, authenticated_user, monkeypatch
):
    import asyncio

    import scripts.stage6_restore_collector as collector_module
    from scripts.stage6_operations import EffectiveRestoreValidationPreflight
    from scripts.stage6_restore_collector import DockerRestoreValidationObserver

    identity = RestoreLabIdentity(
        source_project="b5-restore-source",
        target_project="b5-restore-target",
        source_instance_id="source-id",
        target_instance_id="target-id",
        source_database="b5_source",
    )

    class ExistingCollector:
        def __init__(self, identity):
            self.identity = identity

        def collect(self, _target, *, require_empty=True):
            return SimpleNamespace(
                verified=True,
                simulated=False,
                observed_at=datetime.now(timezone.utc)
                - timedelta(seconds=age_seconds),
                instance_id="target-id",
                database="stage6_restore",
                endpoint="mongo:27017",
                authenticated_user="pdf_mongo_restore",
                validation_authenticated_user="pdf_mongo_restore_validation",
                target_container_id="a" * 64,
                source_container_id="b" * 64,
                target_network_ids=("restore-net",),
                source_network_ids=("source-net",),
                target_running=True,
                source_running=True,
                target_identity_observed=True,
                writer_inventory_complete=True,
                source_probe_outcome="blocked_by_isolation",
                validation_identity_distinct=True,
                validation_credential_valid=True,
                validation_role_minimal=True,
                validation_read_access=True,
                destination_empty=False,
                isolated=True,
                source_reachable=False,
                api_active=False,
                worker_active=False,
                maintenance_active=False,
            )

    class Admin:
        async def command(self, _command):
            return {
                "authInfo": {
                    "authenticatedUsers": [
                        {
                            "user": authenticated_user,
                            "db": "stage6_restore",
                        }
                    ]
                }
            }

    monkeypatch.setattr(
        collector_module.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("172.31.0.9", 27017))],
    )
    client = SimpleNamespace(address=("172.31.0.9", 27017), admin=Admin())
    db = SimpleNamespace(name="stage6_restore", client=client)
    target = {
        "uri": "mongodb://pdf_mongo_restore_validation:secret@mongo:27017/stage6_restore",
        "restore_uri": "mongodb://pdf_mongo_restore:secret@mongo:27017/stage6_restore",
        "instance_id": "target-id",
        "source_instance_id": "source-id",
        "database": "stage6_restore",
        "backup": "backup.archive",
        "backup_sha256": "a" * 64,
        "restore_run_id": "restore-run",
        "restore_lock_path": "/var/lock/restore.lock",
        "processing_enabled": False,
    }
    with pytest.raises(RuntimeError):
        asyncio.run(
            EffectiveRestoreValidationPreflight(
                observer=DockerRestoreValidationObserver(ExistingCollector(identity))
            )
            .inspect(target, db=db, gridfs_db=db)
        )


class _FakeMonotonic:
    def __init__(self, step: float):
        self.value = 100.0
        self.step = step

    def monotonic(self):
        return self.value


class _RestoreCollectionObserver(DockerRestorePreflightObserver):
    def __init__(self, *, identity, clock):
        super().__init__(identity=identity)
        self.clock = clock

    def _project_containers(self, project):
        self.clock.value += self.clock.step
        source = project == self.identity.source_project
        name = f"{project}_writers" if source else f"{project}_restore_internal"
        mongo_id = ("a" if source else "b") * 64
        mongo = {
            "Id": mongo_id,
            "Config": {
                "Labels": {
                    "com.docker.compose.project": project,
                    "com.docker.compose.service": "mongo",
                    "com.pdfinfra.stage6-b5": "true",
                }
            },
            "State": {"Status": "running"},
            "HostConfig": {
                "Privileged": False,
                "NetworkMode": name,
                "RestartPolicy": {"Name": "no"},
            },
            "NetworkSettings": {
                "Networks": {
                    **(
                        {
                            f"{project}_writers": {"IPAddress": "172.30.0.2"},
                            f"{project}_control": {"IPAddress": "172.30.1.2"},
                        }
                        if source
                        else {name: {"IPAddress": "172.31.0.2"}}
                    )
                },
                "Ports": {"27017/tcp": None},
            },
            "Mounts": [
                {
                    "Destination": "/data/db",
                    "Type": "volume",
                    "Name": f"{project}_mongo_data",
                }
            ],
        }
        if source:
            services = {"mongo": mongo}
            for service in (
                "writer", "restart_probe", "external", "controller", "offline"
            ):
                services[service] = {
                    "Id": (service[0] * 64),
                    "Config": {
                        "Labels": {
                            "com.docker.compose.project": project,
                            "com.docker.compose.service": service,
                        }
                    },
                    "State": {"Status": "running"},
                    "HostConfig": {
                        "Privileged": False,
                        "NetworkMode": f"{project}_writers",
                        "RestartPolicy": {
                            "Name": (
                                "unless-stopped"
                                if service in {"writer", "restart_probe"}
                                else "no"
                            )
                        },
                    },
                }
            return services
        context = {
            "Id": "c" * 64,
            "Config": {
                "Labels": {
                    "com.docker.compose.project": project,
                    "com.docker.compose.service": "restore_context",
                }
            },
            "State": {"Status": "running"},
            "HostConfig": {
                "Privileged": False,
                "NetworkMode": name,
                "RestartPolicy": {"Name": "no"},
            },
            "NetworkSettings": {
                "Networks": {name: {"IPAddress": "172.31.0.3"}}
            },
        }
        return {"mongo": mongo, "restore_context": context}

    def _project_networks(self, project):
        self.clock.value += self.clock.step
        source = project == self.identity.source_project
        if source:
            return [
                {
                    "Id": f"{index + 1:x}" * 64,
                    "Name": f"{project}_{name}",
                    "Internal": name in {"offline", "external"},
                    "Labels": {"com.docker.compose.project": project},
                }
                for index, name in enumerate(
                    ("writers", "control", "offline", "external")
                )
            ]
        return [
            {
                "Id": "5" * 64,
                "Name": f"{project}_restore_internal",
                "Internal": True,
                "Labels": {"com.docker.compose.project": project},
            }
        ]

    def _project_volumes(self, project):
        self.clock.value += self.clock.step
        suffixes = ("mongo_data",) if project == self.identity.source_project else (
            "mongo_data", "mongo_config"
        )
        return [
            {
                "Name": f"{project}_{suffix}",
                "Driver": "local",
                "Scope": "local",
                "Labels": {
                    "com.docker.compose.project": project,
                    "com.docker.compose.volume": suffix,
                },
            }
            for suffix in suffixes
        ]

    def _root_probe(self, container_id):
        self.clock.value += self.clock.step
        if container_id == "a" * 64:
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
        users = {}
        for kind, database in databases.items():
            role = {
                "application": "pdfinfra_application_v1",
                "backup": "pdfinfra_backup_v1",
                "restore": "pdfinfra_restore_v1",
                "restore_validation": "pdfinfra_restore_validation_v1",
                "inspector": "pdfinfra_inspector_v1",
                "testing": "pdfinfra_testing_v1",
                "async_processing": "pdfinfra_async_processing_v1",
            }[kind]
            users[kind] = {
                "roles": [{"role": role, "db": database}],
                "inheritedRoles": [{"role": role, "db": database}],
                "inheritedPrivileges": self._expected_privileges(kind, database),
            }
        return {
            "version": "8.0.38",
            "database_collections": [],
            "database_counts": {},
            "users": users,
        }

    def _run(self, *args, **_kwargs):
        self.clock.value += self.clock.step
        if "python" in args:
            return json.dumps(
                {
                    "source_blocked": True,
                    "restore_authenticated": True,
                    "restore_username": "pdf_mongo_restore",
                    "restore_database": "stage6_restore",
                    "restore_endpoint": "172.31.0.2:27017",
                    "restore_list_collections": True,
                    "restore_read_denied": True,
                    "validation_authenticated": True,
                    "validation_username": "pdf_mongo_restore_validation",
                    "validation_database": "stage6_restore",
                    "validation_endpoint": "172.31.0.2:27017",
                    "validation_read_access": True,
                    "validation_write_denied": True,
                    "inspector_authenticated": True,
                    "inspector_username": "pdf_mongo_inspector",
                    "inspector_database": "admin",
                    "inspector_endpoint": "172.31.0.2:27017",
                    "currentop_ok": True,
                    "currentop_count": 1,
                    "api_active": False,
                    "worker_active": False,
                    "maintenance_active": False,
                    "inspector_credentials_absent_from_writers": True,
                }
            )
        return "mongorestore version: 100.20.1"


def _collect_with_fake_duration(monkeypatch, *, step):
    clock = _FakeMonotonic(step)
    start = datetime(2026, 12, 3, tzinfo=timezone.utc)

    class FakeDateTime:
        @staticmethod
        def now(_tz):
            return start + timedelta(seconds=clock.value - 100)

    monkeypatch.setattr(collector_module, "time", clock, raising=False)
    monkeypatch.setattr(collector_module, "datetime", FakeDateTime)
    identity = RestoreLabIdentity(
        source_project="b5-restore-source",
        target_project="b5-restore-target",
        source_instance_id="source-id",
        target_instance_id="target-id",
        source_database="b5_source",
    )
    target = SimpleNamespace(
        uri="mongodb://pdf_mongo_restore:placeholder@mongo:27017/stage6_restore",
        instance_id="target-id",
        source_instance_id="source-id",
        allowlisted_instance_id="target-id",
        database="stage6_restore",
        isolated=True,
    )
    observer = _RestoreCollectionObserver(
        identity=identity,
        clock=clock,
    )
    return observer.collect(target), start


def test_live_collection_fails_closed_after_monotonic_duration_exceeds_30s(monkeypatch):
    with pytest.raises(RuntimeError, match="30-second freshness"):
        _collect_with_fake_duration(monkeypatch, step=8)


def test_live_collection_within_limit_keeps_the_start_timestamp(monkeypatch):
    observation, start = _collect_with_fake_duration(monkeypatch, step=2)
    assert observation.observed_at == start


def test_live_collection_accepts_the_exact_30_second_boundary(monkeypatch):
    observation, start = _collect_with_fake_duration(monkeypatch, step=3)
    assert observation.observed_at == start


def test_interrupted_a2_evidence_loader_binds_checkpoint_and_resource_fingerprints(
    tmp_path,
):
    evidence = {
        "read_only": True,
        "simulated": False,
        "journal": {
            "run_id": "dc36296d-7c3d-45ad-82cd-2960d1353cff",
            "records": [
                {
                    "sequence": 36,
                    "hash": "2d0ba67bbc633999f89c1fed52e6a0c88c18151b5cf94582040bb387d61ea480",
                    "event": "operation_started",
                    "operation": "recover_mongo",
                    "phase": "mongo_recovered",
                }
            ],
        },
        "lock": {"state": "active", "pid": 693233},
        "resources": {
            "mongo": {
                "id": "mongo-id",
                "mounts": {
                    "/data/db": "mongo-data",
                    "/data/configdb": "configdb-volume",
                },
            },
            "writer": {"id": "writer-id"},
            "restart_probe": {"id": "restart-probe-id"},
            "networks": {
                "writers": "writers-network",
                "control": "control-network",
                "offline": "offline-network",
                "external": "external-network",
            },
        },
    }
    path = tmp_path / "recovery-evidence.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")

    checkpoint, expected = _load_interrupted_a2_recovery_evidence(path)

    assert checkpoint == {
        "run_id": "dc36296d-7c3d-45ad-82cd-2960d1353cff",
        "sequence": 36,
        "hash": "2d0ba67bbc633999f89c1fed52e6a0c88c18151b5cf94582040bb387d61ea480",
        "owner_pid": 693233,
    }
    assert expected["mongo_container_id"] == "mongo-id"
    assert expected["mongo_data_volume"] == "mongo-data"
    assert expected["evidence_sha256"]

    evidence["journal"]["records"][0]["hash"] = "f" * 64
    path.write_text(json.dumps(evidence), encoding="utf-8")
    with pytest.raises(RuntimeError, match="reviewed interrupted A2"):
        _load_interrupted_a2_recovery_evidence(path)


def test_aborted_a2_checkpoint_loader_pins_the_new_ambiguous_run_and_lock(
    monkeypatch, tmp_path
):
    import importlib
    import sys

    evidence = {
        "read_only": True,
        "simulated": False,
        "journal": {
            "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
            "records": [
                {
                    "sequence": 90,
                    "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
                    "hash": "a89c38f0cd9df8920d304576fdecf8e8926f30fcbc73d6d6337d33bbfa39d5a0",
                    "previous_hash": "a6d55c8eb403f4ef357a890667cd0428f339ab0e3b1ef11a34a15c4e4c64e834",
                    "event": "operation_started",
                    "phase": "mongo_recovered",
                    "operation": "recover_mongo",
                },
                {
                    "sequence": 91,
                    "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
                    "hash": "27d8aa952a66190d6d9f011cf3f470b4d057ea8f2a896ba194fa7a7f02aaa5eb",
                    "previous_hash": "a89c38f0cd9df8920d304576fdecf8e8926f30fcbc73d6d6337d33bbfa39d5a0",
                    "event": "operation_outcome_ambiguous",
                    "phase": "mongo_recovered",
                    "operation": "recover_mongo",
                    "error_type": "IsolationError",
                },
                {
                    "sequence": 92,
                    "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
                    "hash": "c1bd9cb4917601d88e92f3325e8c10e0bf9f5cbe4471a958f7af8714504d9be3",
                    "previous_hash": "27d8aa952a66190d6d9f011cf3f470b4d057ea8f2a896ba194fa7a7f02aaa5eb",
                    "event": "run_aborted",
                    "phase": "aborted",
                },
            ],
        },
        "lock": {"state": "released", "pid": 1010890},
        "resources": {
            "mongo": {
                "id": "a" * 64,
                "mounts": {
                    "/data/db": "mongo-data",
                    "/data/configdb": "configdb-volume",
                },
            },
            "writer": {
                "id": "b" * 64,
                "expected_restart_policy": "unless-stopped",
            },
            "restart_probe": {
                "id": "c" * 64,
                "expected_restart_policy": "unless-stopped",
            },
            "networks": {
                "writers": "1" * 64,
                "control": "2" * 64,
                "offline": "3" * 64,
                "external": "4" * 64,
            },
        },
    }
    path = tmp_path / "reviewed-baseline.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    shared = tmp_path / "shared-state"
    shared.mkdir()
    (shared / "offline.lock").write_text("released", encoding="utf-8")
    records = [
        {
            "sequence": 90,
            "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
            "event": "operation_started",
            "phase": "mongo_recovered",
            "operation": "recover_mongo",
            "hash": "a89c38f0cd9df8920d304576fdecf8e8926f30fcbc73d6d6337d33bbfa39d5a0",
            "previous_hash": "a6d55c8eb403f4ef357a890667cd0428f339ab0e3b1ef11a34a15c4e4c64e834",
        },
        {
            "sequence": 91,
            "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
            "event": "operation_outcome_ambiguous",
            "phase": "mongo_recovered",
            "operation": "recover_mongo",
            "error_type": "IsolationError",
            "hash": "27d8aa952a66190d6d9f011cf3f470b4d057ea8f2a896ba194fa7a7f02aaa5eb",
            "previous_hash": "a89c38f0cd9df8920d304576fdecf8e8926f30fcbc73d6d6337d33bbfa39d5a0",
        },
        {
            "sequence": 92,
            "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
            "event": "run_aborted",
            "phase": "aborted",
            "hash": "c1bd9cb4917601d88e92f3325e8c10e0bf9f5cbe4471a958f7af8714504d9be3",
            "previous_hash": "27d8aa952a66190d6d9f011cf3f470b4d057ea8f2a896ba194fa7a7f02aaa5eb",
        },
    ]
    fake_maintenance = SimpleNamespace(
        read_journal=lambda _path: records,
        _read_lock_state=lambda _data: {"state": "released", "pid": 1010890},
    )
    original_import = importlib.import_module

    def import_module(name, package=None):
        if name == "src.maintenance.offline_maintenance":
            return fake_maintenance
        return original_import(name, package)

    monkeypatch.setattr(importlib, "import_module", import_module)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(stage6_b5_lab_module, "SHARED_STATE", shared)
    monkeypatch.setattr(stage6_b5_lab_module, "MS3_SOURCE", tmp_path / "ms3")

    checkpoint, expected = stage6_b5_lab_module._load_aborted_a2_recovery_checkpoint(
        path
    )

    assert checkpoint == {
        "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
        "sequence": 90,
        "hash": "a89c38f0cd9df8920d304576fdecf8e8926f30fcbc73d6d6337d33bbfa39d5a0",
        "terminal_sequence": 91,
        "terminal_hash": "27d8aa952a66190d6d9f011cf3f470b4d057ea8f2a896ba194fa7a7f02aaa5eb",
        "abort_sequence": 92,
        "abort_hash": "c1bd9cb4917601d88e92f3325e8c10e0bf9f5cbe4471a958f7af8714504d9be3",
        "operation": "recover_mongo",
        "error_type": "IsolationError",
        "owner_pid": 1010890,
    }
    assert expected["mongo_container_id"] == "a" * 64
    assert expected["evidence_sha256"]

    records[-1]["hash"] = "f" * 64
    with pytest.raises(RuntimeError, match="terminal abort checkpoint"):
        stage6_b5_lab_module._load_aborted_a2_recovery_checkpoint(path)

    records[:] = [
        {
            "sequence": 90,
            "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
            "event": "operation_started",
            "phase": "mongo_recovered",
            "operation": "recover_mongo",
            "hash": "a" * 64,
            "previous_hash": "0" * 64,
        },
        {
            "sequence": 91,
            "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
            "event": "operation_completed",
            "phase": "mongo_recovered",
            "operation": "recover_mongo",
            "hash": "b" * 64,
            "previous_hash": "a" * 64,
        },
        {
            "sequence": 92,
            "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
            "event": "operation_started",
            "phase": "mongo_recovered",
            "operation": "inspect_connections",
            "hash": "c" * 64,
            "previous_hash": "b" * 64,
        },
        {
            "sequence": 93,
            "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
            "event": "operation_outcome_ambiguous",
            "phase": "mongo_recovered",
            "operation": "inspect_connections",
            "error_type": "DockerCommandError",
            "hash": "d" * 64,
            "previous_hash": "c" * 64,
        },
        {
            "sequence": 94,
            "run_id": "1d2bb347-b0d6-4b4f-8e27-d61fd1b61b3c",
            "event": "run_aborted",
            "phase": "aborted",
            "hash": "e" * 64,
            "previous_hash": "d" * 64,
        },
    ]
    evidence["journal"]["records"] = records
    path.write_text(json.dumps(evidence), encoding="utf-8")
    checkpoint, _ = stage6_b5_lab_module._load_aborted_a2_recovery_checkpoint(
        path
    )
    assert checkpoint["operation"] == "inspect_connections"
    assert checkpoint["error_type"] == "DockerCommandError"
    assert checkpoint["sequence"] == 92
