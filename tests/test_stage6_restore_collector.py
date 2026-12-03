from __future__ import annotations

import re
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import scripts.stage6_restore_collector as collector_module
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
    assert isinstance(provider.observer, DockerRestorePreflightObserver)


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


def test_b5_compose_has_separate_internal_default_networks_and_no_host_ports():
    from pathlib import Path

    compose = (
        Path(__file__)
        .with_name("mongo_restore_b5")
        .joinpath("compose.yml")
        .read_text(encoding="utf-8")
    )
    assert "ports:" not in compose
    assert "image: mongo:8.0.38" in compose
    assert "internal: true" in compose
    assert 'profiles: ["restore"]' in compose
    assert "com.pdfinfra.stage6-b5" in compose
    context = compose.split("restore_context:", 1)[1].split("\nvolumes:", 1)[0]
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
    assert calls[0][1]["extra_env_files"] == (lab.CONTEXT_ENV,)
    assert calls[1][1]["extra_env_files"] == (lab.CONTEXT_ENV,)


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
        name = f"{project}_default"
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
                    name: {
                        "IPAddress": "172.30.0.2" if source else "172.31.0.2"
                    }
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
            return {"mongo": mongo}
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
        return [
            {
                "Id": "1" * 64 if source else "2" * 64,
                "Name": f"{project}_default",
                "Internal": True,
                "Labels": {"com.docker.compose.project": project},
            }
        ]

    def _project_volumes(self, project):
        self.clock.value += self.clock.step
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
            for suffix in ("mongo_data", "mongo_config")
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
