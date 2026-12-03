"""Create and retain the two explicitly named B5 restore integration projects."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote, parse_qs, urlsplit
from dataclasses import dataclass


ROOT = Path(__file__).resolve().parents[1]
SOURCE_COMPOSE = ROOT / "tests" / "mongo_isolation" / "compose.yml"
TARGET_COMPOSE = ROOT / "tests" / "mongo_restore_b5" / "compose.yml"
COMPOSE = TARGET_COMPOSE
ROLE_MATRIX = ROOT / "tests" / "mongo_privileges" / "roles.json"
SOURCE_PROJECT = "b52-execution-source-20261203"
TARGET_PROJECT = "b52-execution-target-20261203"
INSTANCE_SOURCE = "b52-execution-source-mongo-20261203"
INSTANCE_TARGET = "b52-execution-restore-mongo-20261203"
DOCKER = shutil.which("docker") or "/usr/bin/docker"
DOCKER_HOST = "unix:///run/docker-stage6/docker.sock"
DOCKER_SOCKET = Path(DOCKER_HOST.removeprefix("unix://"))
STATE = Path.home() / ".local" / "share" / "pdfinfraestructure" / "b5-2-execution"
MS3_COMMIT = "25b03a57898829a8ac6b974d23ac1b6d2699ebdf"
MS3_CHECKOUT = ROOT.parent / "pdfcrudservice"
MS3_SOURCE = STATE / f"ms3-{MS3_COMMIT[:7]}"
MS3_RUNTIME = STATE / "ms3-runtime"
BACKUP_INPUT = STATE / "backup-input"
SHARED_STATE = STATE / "shared-state"
CONTEXT_ENV = STATE / "context.env"
TOOLS = STATE / "tools"
PRIVILEGED_NSENTER = TOOLS / "nsenter-authorized"
PRIVILEGED_NSENTER_HELPER = Path(
    "/usr/local/libexec/pdfinfra-b52-nsenter"
)
B52_OFFLINE_OPERATION_TIMEOUT_SECONDS = 180.0
B52_OFFLINE_CONTROLLER_TIMEOUT_SECONDS = 240.0


def _run(
    argv: list[str], *, timeout: int = 180, env: dict[str, str] | None = None
) -> str:
    command_env = os.environ.copy() if env is None else dict(env)
    command_env["DOCKER_HOST"] = DOCKER_HOST
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=command_env,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"B5 command failed ({type(error).__name__})") from error
    if result.returncode:
        raise RuntimeError(
            f"B5 command failed (exit {result.returncode}); "
            "diagnostics withheld to avoid disclosing lab configuration"
        )
    return result.stdout.strip()


def _bind_dedicated_docker_host() -> None:
    configured = os.environ.get("DOCKER_HOST")
    if configured not in (None, DOCKER_HOST):
        raise RuntimeError("B5.2 refuses a Docker endpoint other than its dedicated WSL daemon")
    os.environ["DOCKER_HOST"] = DOCKER_HOST


def _project_has_resources(project: str) -> bool:
    checks = (
        ("ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"),
        ("network", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"),
        ("volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"),
    )
    return any(_run([DOCKER, *args]).strip() for args in checks)


def _prepare_ms3_source() -> None:
    """Export the pinned MS3 source tree without touching its checkout."""
    revision = _run_git(["rev-parse", f"{MS3_COMMIT}^{{commit}}"], cwd=MS3_CHECKOUT)
    if revision != MS3_COMMIT:
        raise RuntimeError("MS3 source commit does not match the approved revision")
    marker = MS3_SOURCE / ".source-revision"
    if MS3_SOURCE.exists():
        if (
            not marker.is_file()
            or marker.read_text(encoding="ascii").strip() != MS3_COMMIT
            or not (MS3_SOURCE / "src" / "maintenance" / "restore_runtime.py").is_file()
            or not (MS3_SOURCE / "pyproject.toml").is_file()
            or not (MS3_SOURCE / "uv.lock").is_file()
                or not (
                    MS3_SOURCE / "src" / "maintenance" / "restore_validation_context.py"
                ).is_file()
                or not (
                    MS3_SOURCE / "src" / "maintenance" / "offline_runtime.py"
                ).is_file()
                or not (
                    MS3_SOURCE / "src" / "maintenance" / "backup_runtime.py"
                ).is_file()
            ):
            raise RuntimeError("existing MS3 source snapshot is not verifiable")
        return

    staging = Path(tempfile.mkdtemp(prefix=".ms3-export-", dir=STATE))
    try:
        archive = staging / "source.tar"
        completed = subprocess.run(
            [
                "git",
                "-C",
                str(MS3_CHECKOUT),
                "archive",
                "--format=tar",
                f"--output={archive}",
                MS3_COMMIT,
                "pyproject.toml",
                "uv.lock",
                "src",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if completed.returncode:
            raise RuntimeError("could not export the pinned MS3 source tree")
        snapshot = staging / "snapshot"
        snapshot.mkdir(mode=0o700)
        with tarfile.open(archive, "r:") as bundle:
            bundle.extractall(snapshot, filter="data")
        (snapshot / ".source-revision").write_text(
            f"{MS3_COMMIT}\n", encoding="ascii"
        )
        if (
            not (snapshot / "src" / "maintenance" / "restore_runtime.py").is_file()
            or not (snapshot / "pyproject.toml").is_file()
            or not (snapshot / "uv.lock").is_file()
            or not (
                snapshot / "src" / "maintenance" / "restore_validation_context.py"
            ).is_file()
            or not (
                snapshot / "src" / "maintenance" / "offline_runtime.py"
            ).is_file()
            or not (
                snapshot / "src" / "maintenance" / "backup_runtime.py"
            ).is_file()
        ):
            raise RuntimeError("pinned MS3 export is incomplete")
        snapshot.rename(MS3_SOURCE)
        for item in sorted(MS3_SOURCE.rglob("*"), reverse=True):
            item.chmod(0o555 if item.is_dir() else 0o444)
        MS3_SOURCE.chmod(0o555)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _run_git(args: list[str], *, cwd: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"MS3 source verification failed ({type(error).__name__})") from error
    if result.returncode:
        raise RuntimeError("MS3 source verification failed")
    return result.stdout.strip()


def _prepare_context_paths() -> None:
    for directory in (BACKUP_INPUT, SHARED_STATE):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
    values = {
        "STAGE6_MS3_SOURCE_PATH": str(MS3_SOURCE),
        "STAGE6_MS3_SOURCE_REVISION": MS3_COMMIT,
        "STAGE6_BACKUP_PATH": str(BACKUP_INPUT),
        "STAGE6_SHARED_STATE_PATH": str(SHARED_STATE),
    }
    if any(
        any(char in value for char in ("\n", "\r", "\x00", "$"))
        for value in values.values()
    ):
        raise RuntimeError("unsafe value in generated B5 context environment")
    CONTEXT_ENV.write_text(
        "".join(f"{key}={value}\n" for key, value in values.items()),
        encoding="utf-8",
    )
    CONTEXT_ENV.chmod(0o600)


def prepare_runtime() -> Path:
    """Install the published MS3 lock into a private WSL venv, without Docker."""
    import grp
    import stat

    if os.name != "posix" or os.geteuid() == 0:
        raise RuntimeError("prepare the B5.2 runtime as the non-root WSL operator")
    if os.getuid() < 1 or os.getgid() < 1:
        raise RuntimeError("B5.2 requires a non-root WSL operator UID/GID")
    uv = shutil.which("uv")
    if not uv:
        raise RuntimeError(
            "uv is unavailable in WSL; install uv for the operator and retry prepare-runtime"
        )
    nsenter = shutil.which("nsenter")
    setpriv = shutil.which("setpriv")
    sudo = shutil.which("sudo")
    if not nsenter or not setpriv or not sudo:
        raise RuntimeError("B5.2 requires nsenter, setpriv and sudo in WSL")
    if not PRIVILEGED_NSENTER_HELPER.is_file():
        raise RuntimeError(
            "the restricted B5.2 nsenter helper is not installed for this operator"
        )
    socket = DOCKER_SOCKET
    try:
        socket_info = socket.stat()
    except OSError as error:
        raise RuntimeError("the WSL Docker socket is unavailable") from error
    if not stat.S_ISSOCK(socket_info.st_mode):
        raise RuntimeError("the configured WSL Docker path is not a socket")
    docker_gid = grp.getgrnam("docker").gr_gid
    if socket_info.st_uid != 0 or socket_info.st_gid != docker_gid:
        raise RuntimeError("the Docker socket ownership is not root:docker")
    if (
        socket_info.st_uid == os.getuid()
        or socket_info.st_gid == os.getgid()
        or socket_info.st_mode & stat.S_IRWXO
    ):
        raise RuntimeError(
            "the Docker socket would be accessible after setpriv clears supplementary groups"
        )

    environment = os.environ.copy()
    environment["UV_PROJECT_ENVIRONMENT"] = str(MS3_RUNTIME)
    environment["UV_PYTHON_DOWNLOADS"] = "automatic"
    _run(
        [
            uv,
            "sync",
            "--locked",
            "--no-dev",
            "--no-install-project",
            "--python",
            "3.12",
            "--project",
            str(MS3_SOURCE),
        ],
        timeout=1800,
        env=environment,
    )
    python = MS3_RUNTIME / "bin" / "python"
    check = subprocess.run(
        [
            uv,
            "run",
            "--locked",
            "--project",
            str(MS3_SOURCE),
            str(python),
            "-c",
            (
                "import motor,pymongo; "
                "from src.maintenance.restore_context import RestoreContext; "
                "from src.maintenance.backup_restore import DockerExecMongoRestoreRunner; "
                "from src.maintenance.restore_runtime import RestoreContextValidationFactory; "
                "from src.maintenance import restore_validation_context; "
                "from src.maintenance.offline_runtime import OfflineRuntimeConfig, "
                "build_offline_reconciliation_runtime; "
                "from src.maintenance.offline_maintenance import OfflineSettings; "
                "from src.maintenance.backup_runtime import BackupRuntimeConfig; "
                "from src.maintenance.backup_dump import DumpRequest"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={
            **environment,
            "PYTHONPATH": str(MS3_SOURCE),
        },
    )
    if check.returncode:
        raise RuntimeError("locked MS3 restore runtime imports failed")
    TOOLS.mkdir(mode=0o700, parents=True, exist_ok=True)
    PRIVILEGED_NSENTER.write_text(
        f"#!/bin/sh\nexec {sudo} -n {PRIVILEGED_NSENTER_HELPER} \"$@\"\n",
        encoding="utf-8",
    )
    PRIVILEGED_NSENTER.chmod(0o700)
    return python


def _identity_config(*, source: bool) -> tuple[dict, dict[str, str]]:
    role_matrix = json.loads(ROLE_MATRIX.read_text(encoding="utf-8"))
    application_database = "b5_source_data" if source else "b5_restore_application"
    restore_database = "b5_source_restore_unused" if source else "stage6_restore"
    testing_database = "b5_source_test" if source else "b5_restore_test"
    async_database = "b5_source_async" if source else "b5_restore_async"
    config = {
        "databases": {
            "application": application_database,
            "testing": testing_database,
            "restore": restore_database,
            "async_processing": async_database,
        },
        "users": {
            "application": "pdf_ms3_app",
            "backup": "pdf_mongo_backup",
            "restore": "pdf_mongo_restore",
            "restore_validation": "pdf_mongo_restore_validation",
            "async_processing": "pdf_async_processing",
            "inspector": "pdf_mongo_inspector",
            "testing": "pdf_ms3_test",
        },
    }
    passwords = {
        username: secrets.token_hex(24)
        for username in config["users"].values()
    }
    return role_matrix, {
        **config,
        "passwords": passwords,
        "application_database": application_database,
        "restore_database": restore_database,
    }


def _env_values(*, source: bool) -> dict[str, str]:
    matrix, identity = _identity_config(source=source)
    passwords = identity["passwords"]
    bootstrap = secrets.token_hex(32)
    uri = lambda user, database: (
        f"mongodb://{user}:{quote(passwords[user], safe='')}@mongo:27017/"
        f"{database}?authSource={database}&directConnection=true"
    )
    inspector_uri = (
        "mongodb://pdf_mongo_inspector:"
        f"{quote(passwords['pdf_mongo_inspector'], safe='')}@mongo:27017/admin"
        "?authSource=admin&directConnection=true"
    )
    return {
        "STAGE6_BOOTSTRAP_USERNAME": "stage6_bootstrap",
        "STAGE6_BOOTSTRAP_PASSWORD": bootstrap,
        "PROVISION_MONGO_ROLE_MATRIX_JSON": json.dumps(
            matrix, separators=(",", ":"), ensure_ascii=True
        ),
        "PROVISION_MONGO_CONFIG_JSON": json.dumps(
            {
                "databases": {
                    key: identity["databases"][key]
                    for key in (
                        "application",
                        "testing",
                        "restore",
                        "async_processing",
                    )
                },
                "users": identity["users"],
            },
            separators=(",", ":"),
            ensure_ascii=True,
        ),
        "PROVISION_MONGO_PASSWORDS_JSON": json.dumps(
            passwords, separators=(",", ":"), ensure_ascii=True
        ),
        "STAGE6_OFFLINE_URI": uri(
            "pdf_ms3_app", identity["application_database"]
        ),
        "STAGE6_BACKUP_URI": uri(
            "pdf_mongo_backup", identity["application_database"]
        ),
        "STAGE6_RESTORE_URI": uri(
            "pdf_mongo_restore", identity["restore_database"]
        ),
        "STAGE6_VALIDATION_URI": uri(
            "pdf_mongo_restore_validation", identity["restore_database"]
        ),
        "STAGE6_INSPECTOR_URI": inspector_uri,
    }


def _write_env(path: Path, values: dict[str, str]) -> None:
    for key, value in values.items():
        if "\n" in value or "\r" in value or "\x00" in value:
            raise ValueError("unsafe newline in generated B5 environment value")
        if "$" in value:
            raise ValueError("unexpected interpolation marker in generated B5 value")
    content = "".join(f"{key}={value}\n" for key, value in values.items())
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)


def prepare() -> Path:
    _bind_dedicated_docker_host()
    if os.name != "posix" or not Path(DOCKER).is_file():
        raise RuntimeError("run this B5 provisioning utility inside WSL")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE.chmod(0o700)
    source_env = STATE / "source.env"
    target_env = STATE / "target.env"
    manifest = STATE / "manifest.json"
    if manifest.exists():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if (
            data.get("source_project") != SOURCE_PROJECT
            or data.get("target_project") != TARGET_PROJECT
        ):
            raise RuntimeError("B5 state manifest identifies a different project")
        if not source_env.is_file() or not target_env.is_file():
            raise RuntimeError("B5 credentials are incomplete; refusing to rotate them")
    else:
        if source_env.exists() or target_env.exists():
            raise RuntimeError("unmatched B5 credential file exists; refusing overwrite")
        if _project_has_resources(SOURCE_PROJECT) or _project_has_resources(
            TARGET_PROJECT
        ):
            raise RuntimeError("B5 project name collision; refusing to adopt resources")
        _write_env(source_env, _env_values(source=True))
        _write_env(target_env, _env_values(source=False))
        manifest_data = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_project": SOURCE_PROJECT,
            "target_project": TARGET_PROJECT,
            "source_instance_id": INSTANCE_SOURCE,
            "target_instance_id": INSTANCE_TARGET,
            "source_compose_file": str(SOURCE_COMPOSE),
            "target_compose_file": str(TARGET_COMPOSE),
            "docker_cli": DOCKER,
            "secrets_stored": True,
            "secrets_in_manifest": False,
        }
        manifest.write_text(
            json.dumps(manifest_data, indent=2) + "\n", encoding="utf-8"
        )
        manifest.chmod(0o600)
    _prepare_ms3_source()
    _prepare_context_paths()
    manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
    manifest_data.update(
        {
            "ms3_source_commit": MS3_COMMIT,
            "ms3_source_path": str(MS3_SOURCE),
            "backup_input_path": str(BACKUP_INPUT),
            "shared_state_path": str(SHARED_STATE),
            "restore_context_socket_mount": False,
            "restore_context_mongo_host_ports": False,
        }
    )
    manifest.write_text(json.dumps(manifest_data, indent=2) + "\n", encoding="utf-8")
    manifest.chmod(0o600)
    return STATE


def _compose(
    project: str,
    env_file: Path,
    *args: str,
    timeout: int = 180,
    extra_env_files: tuple[Path, ...] = (),
    compose_file: Path = TARGET_COMPOSE,
) -> str:
    environment_args = [
        token
        for path in (env_file, *extra_env_files)
        for token in ("--env-file", str(path))
    ]
    return _run(
        [
            DOCKER,
            "compose",
            *environment_args,
            "--project-directory",
            str(compose_file.parent),
            "-p",
            project,
            "-f",
            str(compose_file),
            *args,
        ],
        timeout=timeout,
    )


def provision() -> Path:
    state = prepare()
    _compose(
        SOURCE_PROJECT,
        state / "source.env",
        "--profile",
        "controller",
        "--profile",
        "offline",
        "up",
        "-d",
        "--wait",
        "mongo",
        "writer",
        "restart_probe",
        "external",
        "controller",
        "offline",
        extra_env_files=(CONTEXT_ENV,),
        compose_file=SOURCE_COMPOSE,
    )
    _compose(
        TARGET_PROJECT,
        state / "target.env",
        "--profile",
        "restore",
        "up",
        "-d",
        "--wait",
        "mongo",
        "restore_context",
        timeout=600,
        extra_env_files=(CONTEXT_ENV,),
        compose_file=TARGET_COMPOSE,
    )
    return state


def _read_env(path: Path) -> dict[str, str]:
    return {
        key: value
        for line in path.read_text(encoding="utf-8").splitlines()
        if "=" in line
        for key, value in [line.split("=", 1)]
    }


def _source_isolation_config() -> dict:
    return {
        "project": SOURCE_PROJECT,
        "project_directory": SOURCE_COMPOSE.parent,
        "compose_file": SOURCE_COMPOSE,
        "mongo_service": "mongo",
        "mongo_volume": "mongo_data",
        "writer_network": "writers",
        "controller_network": "control",
        "offline_network": "offline",
        "external_network": "external",
        "writer_services": ("writer", "restart_probe"),
        "writer_network_allowlist": {
            "writer": ("writers",),
            "restart_probe": ("writers",),
        },
        "external_services": ("external",),
        "controller_service": "controller",
        "offline_service": "offline",
        "probe_command": ("python", "/lab/probe.py"),
        "persistent_probe_services": ("writer", "restart_probe"),
        "mongo_auxiliary_volume_mounts": ("/data/configdb",),
        "compose_profiles": ("controller", "offline"),
        "operation_timeout_seconds": B52_OFFLINE_OPERATION_TIMEOUT_SECONDS,
    }


def _b52_runtime_configuration():
    """Build independent A2/A3 configs from this execution's private source env."""
    import importlib
    import sys

    source = str(MS3_SOURCE.resolve())
    if source not in sys.path:
        sys.path.insert(0, source)
    env = _read_env(STATE / "source.env")
    application_uri = urlsplit(env["STAGE6_OFFLINE_URI"])
    backup_uri = urlsplit(env["STAGE6_BACKUP_URI"])
    application_database = application_uri.path.lstrip("/")
    backup_database = backup_uri.path.lstrip("/")
    application_auth_source = parse_qs(application_uri.query).get(
        "authSource", [application_database]
    )[0]
    backup_auth_source = parse_qs(backup_uri.query).get(
        "authSource", [backup_database]
    )[0]
    if (
        application_uri.scheme != "mongodb"
        or backup_uri.scheme != "mongodb"
        or application_uri.hostname != "mongo"
        or backup_uri.hostname != "mongo"
        or application_uri.port != 27017
        or backup_uri.port != 27017
        or application_uri.username != "pdf_ms3_app"
        or backup_uri.username != "pdf_mongo_backup"
        or not application_uri.password
        or not backup_uri.password
        or application_database != backup_database
        or application_auth_source != application_database
        or backup_auth_source != backup_database
    ):
        raise RuntimeError("B5 source application/backup identities are incompatible")

    maintenance = importlib.import_module(
        "src.maintenance.maintenance_config"
    ).MaintenanceSettings()
    offline_module = importlib.import_module("src.maintenance.offline_maintenance")
    runtime_module = importlib.import_module("src.maintenance.offline_runtime")
    backup_runtime = importlib.import_module("src.maintenance.backup_runtime")
    backup_dump = importlib.import_module("src.maintenance.backup_dump")
    offline_settings = offline_module.OfflineSettings(
        operation_timeout_seconds=B52_OFFLINE_CONTROLLER_TIMEOUT_SECONDS,
        total_timeout_seconds=maintenance.offline_total_timeout_seconds,
    )
    lock_path = SHARED_STATE / "offline.lock"
    journal_path = SHARED_STATE / "offline.journal.jsonl"
    offline_config = runtime_module.OfflineRuntimeConfig(
        database_name=application_database,
        collection_name="processed_pdfs",
        lock_path=lock_path,
        journal_path=journal_path,
        mongo_identity=f"{application_uri.username}@{application_database}",
        mongo_username=application_uri.username,
        mongo_password=unquote(application_uri.password),
        auth_source=application_auth_source,
        batch_size=100,
        max_upload_bytes=5 * 1024 * 1024,
    )
    backup_config = backup_runtime.BackupRuntimeConfig(
        enabled=True,
        destination_directory=BACKUP_INPUT,
        temporary_directory=STATE / "private-tmp",
        lock_path=lock_path,
        journal_path=journal_path,
        mongo_data_directory=STATE / "source-mongo-data",
        request=backup_dump.DumpRequest(
            uri=env["STAGE6_BACKUP_URI"],
            database=backup_database,
            collections=("processed_pdfs", "fs.files", "fs.chunks"),
        ),
        mongo_version="8.0.38",
    )
    return offline_config, offline_settings, backup_config


def _validate_a2_topology_restore_gate(
    result,
    *,
    journal_path: Path,
    lock_path: Path,
    read_journal,
    read_lock_state,
    backup_storage_paths: tuple[Path, ...] = (),
    preserved_failed_backup: tuple[Path, str, str, str] | None = None,
    preserved_successful_backup: tuple[Path, str, str, str] | None = None,
) -> tuple[str, str]:
    if not callable(getattr(result, "to_dict", None)):
        raise RuntimeError("A2 result is missing its typed public report")
    public_result = result.to_dict()
    inventory = public_result.get("inventory")
    report_id = inventory.get("report_id") if isinstance(inventory, dict) else None
    items = inventory.get("items") if isinstance(inventory, dict) else None
    actions = public_result.get("actions")
    decisions = public_result.get("decisions")
    if (
        not isinstance(report_id, str)
        or not report_id
        or not isinstance(items, list)
        or not isinstance(actions, list)
        or not isinstance(decisions, list)
    ):
        raise RuntimeError("A2 result is incomplete; refusing topology restoration")
    if any(
        not isinstance(item, dict)
        or "ambiguous" in str(item.get("classification", "")).lower()
        for item in items
    ) or any(
        not isinstance(action, dict)
        or "ambiguous" in str(action.get("outcome", "")).lower()
        for action in actions
    ) or any(
        not isinstance(decision, dict)
        or "ambiguous" in str(decision.get("outcome", "")).lower()
        for decision in decisions
    ):
        raise RuntimeError("A2 contains ambiguous results; refusing topology restoration")

    records = read_journal(journal_path)
    if not records:
        raise RuntimeError("A2 journal is empty; refusing topology restoration")
    inventory_records = [
        record
        for record in records
        if record.get("event") == "offline_inventory_completed"
        and record.get("report_id") == report_id
    ]
    if len(inventory_records) != 1:
        raise RuntimeError(
            "A2 report does not identify exactly one journal run; refusing topology restoration"
        )
    run_id = inventory_records[0].get("run_id")
    run_records = [record for record in records if record.get("run_id") == run_id]
    if (
        not run_id
        or not run_records
        or run_records[-1].get("event") != "offline_window_closed"
        or any(record.get("event") == "run_aborted" for record in run_records)
        or not any(
            record.get("event") == "offline_window_opened"
            for record in run_records
        )
        or not any(
            record.get("event") == "offline_inventory_completed"
            and record.get("report_id") == report_id
            for record in run_records
        )
        or any(
            record.get("event") in {"offline_window_revoked", "recovery_required"}
            for record in run_records
        )
        or any(
            "ambiguous" in str(record.get("event", "")).lower()
            or (
                record.get("event") in {
                    "candidate_action_result",
                    "candidate_operation_result",
                    "operation_outcome",
                    "operation_outcome_ambiguous",
                }
                and "ambiguous" in str(record.get("outcome", "")).lower()
            )
            for record in run_records
        )
        or any(
            not isinstance(action, dict)
            or not isinstance(action.get("candidate_id"), str)
            or not isinstance(action.get("action"), str)
            or not any(
                record.get("event") == "candidate_approval_granted"
                and record.get("report_id") == report_id
                and record.get("candidate_id") == action["candidate_id"]
                and record.get("action") == action["action"]
                for record in run_records
            )
            for action in actions
        )
    ):
        raise RuntimeError(
            "A2 journal does not prove a clean closed window; refusing topology restoration"
        )
    a2_end = max(
        index
        for index, record in enumerate(records)
        if record.get("run_id") == run_id
    )
    later_records = records[a2_end + 1 :]
    if later_records:
        later_runs = []
        for record in later_records:
            current_run_id = record.get("run_id")
            if not current_run_id:
                raise RuntimeError(
                    "journal has unsafe records after A2; refusing topology restoration"
                )
            if not later_runs or later_runs[-1][0].get("run_id") != current_run_id:
                later_runs.append([record])
            else:
                later_runs[-1].append(record)
        if len(later_runs) > 4 or len(
            {group[0].get("run_id") for group in later_runs}
        ) != len(later_runs):
            raise RuntimeError(
                "journal has unsafe records after A2; refusing topology restoration"
            )
        preflight_abort = [
            ("run_started", "preflight", None),
            ("operation_started", "preflight", "validate_preconditions"),
            ("operation_outcome_ambiguous", "preflight", "validate_preconditions"),
            ("run_aborted", "aborted", None),
        ]
        backup_operations = (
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
        failed_backup = [("run_started", "preflight", None)]
        completed_phases = {
            ("control_restarts", "network_quarantined"): "network_quarantined",
            ("drain_writers", "writers_drained"): "writers_drained",
            ("wait_mongo_ready", "mongo_recovered"): "mongo_recovered",
        }
        for operation, phase in backup_operations:
            failed_backup.extend(
                (
                    ("operation_started", phase, operation),
                    ("operation_completed", phase, operation),
                )
            )
            completed_phase = completed_phases.get((operation, phase))
            if completed_phase:
                failed_backup.append(
                    ("phase_completed", completed_phase, None)
                )
        failed_backup.extend(
            (
                ("offline_window_opened", "reconcile", None),
                ("backup_run_started", "backup", None),
                ("backup_run_failed", "backup", None),
                ("offline_window_closed", "reconcile", None),
            )
        )
        published_backup_failure = failed_backup.copy()
        published_backup_failure[-2:-1] = [
            ("backup_dump_started", "backup", None),
            ("backup_dump_completed", "backup", None),
            ("backup_run_failed", "backup", None),
        ]
        successful_backup_run = failed_backup.copy()
        successful_backup_run[-2:-1] = [
            ("backup_dump_started", "backup", None),
            ("backup_dump_completed", "backup", None),
            ("backup_run_completed", "backup", None),
        ]
        preflight_pattern = [
            ("run_started", "preflight", None),
            ("operation_started", "preflight", "validate_preconditions"),
            ("operation_outcome_ambiguous", "preflight", "validate_preconditions"),
            ("run_aborted", "aborted", None),
        ]
        if len(later_runs) == 4:
            allowed_run_patterns = [
                ("preflight_abort", preflight_pattern),
                ("backup_destination_failure", failed_backup),
                (
                    "published_backup_validation_failure",
                    published_backup_failure,
                ),
                ("successful_a3", successful_backup_run),
            ]
        elif len(later_runs) == 3:
            allowed_run_patterns = [
                ("preflight_abort", preflight_pattern),
                ("backup_destination_failure", failed_backup),
                (
                    "published_backup_validation_failure",
                    published_backup_failure,
                ),
            ]
        elif len(later_runs) == 2:
            first_shape = [
                (record.get("event"), record.get("phase"), record.get("operation"))
                for record in later_runs[0]
            ]
            second_shape = [
                (record.get("event"), record.get("phase"), record.get("operation"))
                for record in later_runs[1]
            ]
            if first_shape == preflight_pattern and second_shape == published_backup_failure:
                allowed_run_patterns = [
                    ("preflight_abort", preflight_pattern),
                    (
                        "published_backup_validation_failure",
                        published_backup_failure,
                    ),
                ]
            else:
                allowed_run_patterns = [
                    ("preflight_abort", preflight_pattern),
                    ("backup_destination_failure", failed_backup),
                ]
        elif len(later_runs) == 1:
            single_run_shape = [
                (record.get("event"), record.get("phase"), record.get("operation"))
                for record in later_runs[0]
            ]
            published_failure = single_run_shape == published_backup_failure
            allowed_run_patterns = [
                (
                    "preflight_abort"
                    if single_run_shape == preflight_pattern
                    else (
                        "published_backup_validation_failure"
                        if published_failure
                        else "backup_destination_failure"
                    ),
                    preflight_pattern
                    if single_run_shape == preflight_pattern
                    else (
                        published_backup_failure if published_failure else failed_backup
                    ),
                )
            ]
        else:
            allowed_run_patterns = []
        if len(later_runs) != len(allowed_run_patterns):
            raise RuntimeError(
                "journal has unsafe records after A2; refusing topology restoration"
            )
        for later_run, (pattern, expected) in zip(
            later_runs, allowed_run_patterns
        ):
            later_run_id = later_run[0].get("run_id") if later_run else None
            if not later_run_id or [
                (record.get("event"), record.get("phase"), record.get("operation"))
                for record in later_run
            ] != expected:
                raise RuntimeError(
                    "journal has unsafe records after A2; refusing topology restoration"
                )
            if pattern == "preflight_abort":
                if (
                    later_run[2].get("error_type") != "IsolationError"
                    or later_run[3].get("safe_to_mutate") is not False
                ):
                    raise RuntimeError(
                        "journal has unsafe records after A2; refusing topology restoration"
                    )
            else:
                if (
                    (
                        pattern == "backup_destination_failure"
                        and later_run[-2].get("exception_type") != "FileNotFoundError"
                    )
                    or (
                        pattern == "published_backup_validation_failure"
                        and later_run[-2].get("exception_type") != "ValueError"
                    )
                    or any(
                        record.get("verified") is not True
                        or record.get("simulated") is not False
                        for record in later_run
                        if record.get("event") == "operation_completed"
                    )
                ):
                    raise RuntimeError(
                        "journal has unsafe records after A2; refusing topology restoration"
                    )
                if pattern in {
                    "published_backup_validation_failure",
                    "successful_a3",
                }:
                    preserved_backup = (
                        preserved_failed_backup
                        if pattern == "published_backup_validation_failure"
                        else preserved_successful_backup
                    )
                    if preserved_backup is None:
                        raise RuntimeError(
                            "A3 artifact identity is not pinned; "
                            "refusing topology restoration"
                        )
                    (
                        artifact,
                        expected_run_id,
                        expected_sha256,
                        expected_manifest_sha256,
                    ) = preserved_backup
                    try:
                        manifest_bytes = (artifact / "manifest.json").read_bytes()
                        manifest = json.loads(manifest_bytes)
                        archive = artifact / "archive.archive"
                        archive_size = archive.stat().st_size
                        archive_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
                    except (OSError, ValueError) as error:
                        raise RuntimeError(
                            "failed A3 artifact cannot be verified; "
                            "refusing topology restoration"
                        ) from error
                    dump_events = [
                        record
                        for record in later_run
                        if record.get("event") == "backup_dump_completed"
                    ]
                    terminal_event = (
                        "backup_run_completed"
                        if pattern == "successful_a3"
                        else "backup_run_failed"
                    )
                    if (
                        len(dump_events) != 1
                        or later_run[-3].get("run_id") != expected_run_id
                        or dump_events[0].get("run_id") != expected_run_id
                        or dump_events[0].get("database") != manifest.get("database")
                        or dump_events[0].get("bytes_written") != archive_size
                        or manifest.get("run_id") != expected_run_id
                        or manifest.get("sha256") != expected_sha256
                        or hashlib.sha256(manifest_bytes).hexdigest()
                        != expected_manifest_sha256
                        or archive_hash != expected_sha256
                        or manifest.get("size_bytes") != archive_size
                        or not artifact.is_dir()
                        or artifact.is_symlink()
                        or later_run[-2].get("event") != terminal_event
                        or (
                            pattern == "successful_a3"
                            and (
                                later_run[-2].get("backup") != artifact.name
                                or "exception_type" in later_run[-2]
                            )
                        )
                        or {entry.name for entry in artifact.iterdir()}
                        != {"manifest.json", "archive.archive"}
                    ):
                        raise RuntimeError(
                            "failed A3 artifact identity or integrity changed; "
                            "refusing topology restoration"
                        )
        for path in backup_storage_paths:
            path = Path(path)
            preserved_artifacts = {
                backup[0].resolve()
                for backup in (
                    preserved_failed_backup,
                    preserved_successful_backup,
                )
                if backup is not None
            }
            if preserved_artifacts and path.resolve() in {
                artifact.parent for artifact in preserved_artifacts
            }:
                if (
                    not path.is_dir()
                    or path.is_symlink()
                    or {entry.resolve() for entry in path.iterdir()}
                    != preserved_artifacts
                ):
                    raise RuntimeError(
                        "backup storage contains unexpected artifacts; "
                        "refusing topology restoration"
                    )
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not path.is_dir() or path.is_symlink() or any(path.iterdir()):
                raise RuntimeError(
                    "backup or temporary artifacts exist after failed A3; "
                    "refusing topology restoration"
                )
    lock_state = read_lock_state(lock_path.read_bytes())
    if not isinstance(lock_state, dict) or lock_state.get("state") != "released":
        raise RuntimeError(
            "A2 operator lock is not released; refusing topology restoration"
        )
    return report_id, run_id


async def restore_source_topology_after_a2(
    result,
    *,
    runner,
    successful_backup: tuple[Path, str, str, str] | None = None,
) -> dict:
    """Re-enable the source only after a cleanly completed, closed A2 cycle."""
    import importlib
    from scripts.offline_admin import run_offline_administration

    maintenance = importlib.import_module(
        "src.maintenance.offline_maintenance"
    )
    report_id, run_id = _validate_a2_topology_restore_gate(
        result,
        journal_path=SHARED_STATE / "offline.journal.jsonl",
        lock_path=SHARED_STATE / "offline.lock",
        read_journal=maintenance.read_journal,
        read_lock_state=maintenance._read_lock_state,
        backup_storage_paths=(
            BACKUP_INPUT,
            STATE / "backups",
            STATE / "private-tmp",
        ),
        preserved_failed_backup=(
            BACKUP_INPUT
            / "backup-20261203T213020.765318Z-f0726aa6-9e59-46b5-8686-c38f27f7ff48",
            "f0726aa6-9e59-46b5-8686-c38f27f7ff48",
            "f0f527c1f0983a80a1128bc1896f537a63f7d6d04ce29a919bafe29002e97d82",
            "11b7bd41568f845d01c404974b2e29adc36dbf4aab9dce8f8044bef7cb45496a",
        ),
        preserved_successful_backup=successful_backup,
    )

    confirmation = (
        "I_VERIFIED_A2_COMPLETED_WITH_CLOSED_WINDOW_AND_CLEAN_JOURNAL"
    )

    async def restore(adapter):
        return await adapter.restore_initial_topology(
            operator_confirmation=confirmation
        )

    evidence = await run_offline_administration(
        _source_isolation_config(),
        runner=runner,
        runtime=restore,
    )
    if (
        evidence.operation != "restore_initial_topology"
        or evidence.verified is not True
        or evidence.simulated is not False
        or evidence.details.get("initial_topology_verified") is not True
        or evidence.details.get("same_volume") is not True
    ):
        raise RuntimeError("source topology restoration evidence is incomplete")
    return {
        "a2_report_id": report_id,
        "run_id": run_id,
        "operation": evidence.operation,
        "verified": evidence.verified,
        "details": evidence.details,
    }


def _load_interrupted_a2_recovery_evidence(path: Path) -> tuple[dict, dict]:
    """Bind recovery to the saved, sanitized observation of the interrupted run."""
    import hashlib

    raw = path.read_bytes()
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError("interrupted A2 recovery evidence is invalid") from error
    journal = document.get("journal")
    records = journal.get("records") if isinstance(journal, dict) else None
    latest = records[-1] if isinstance(records, list) and records else None
    resources = document.get("resources")
    networks = resources.get("networks") if isinstance(resources, dict) else None
    mongo = resources.get("mongo") if isinstance(resources, dict) else None
    writer = resources.get("writer") if isinstance(resources, dict) else None
    restart_probe = (
        resources.get("restart_probe") if isinstance(resources, dict) else None
    )
    lock = document.get("lock")
    if (
        document.get("read_only") is not True
        or document.get("simulated") is not False
        or not isinstance(journal, dict)
        or journal.get("run_id") != "dc36296d-7c3d-45ad-82cd-2960d1353cff"
        or not isinstance(latest, dict)
        or latest.get("sequence") != 36
        or latest.get("event") != "operation_started"
        or latest.get("operation") != "recover_mongo"
        or latest.get("phase") != "mongo_recovered"
        or latest.get("hash")
        != "2d0ba67bbc633999f89c1fed52e6a0c88c18151b5cf94582040bb387d61ea480"
        or not isinstance(lock, dict)
        or lock.get("state") != "active"
        or lock.get("pid") != 693233
        or not isinstance(mongo, dict)
        or not isinstance(writer, dict)
        or not isinstance(restart_probe, dict)
        or not isinstance(networks, dict)
    ):
        raise RuntimeError("saved evidence does not identify the reviewed interrupted A2")
    mounts = mongo.get("mounts")
    if (
        not isinstance(mounts, dict)
        or not isinstance(mounts.get("/data/db"), str)
        or not isinstance(mounts.get("/data/configdb"), str)
        or not all(
            isinstance(networks.get(name), str)
            for name in ("writers", "control", "offline", "external")
        )
    ):
        raise RuntimeError("saved recovery evidence omits resource fingerprints")
    expected = {
        "mongo_container_id": mongo.get("id"),
        "writer_container_ids": {
            "writer": writer.get("id"),
            "restart_probe": restart_probe.get("id"),
        },
        "network_ids": {
            name: networks[name]
            for name in ("writers", "control", "offline", "external")
        },
        "mongo_data_volume": mounts["/data/db"],
        "mongo_configdb_volume": mounts["/data/configdb"],
        "writer_restart_policies": {
            "writer": "unless-stopped",
            "restart_probe": "unless-stopped",
        },
        "evidence_sha256": hashlib.sha256(raw).hexdigest(),
    }
    if (
        not isinstance(expected["mongo_container_id"], str)
        or not isinstance(expected["writer_container_ids"]["writer"], str)
        or not isinstance(expected["writer_container_ids"]["restart_probe"], str)
    ):
        raise RuntimeError("saved recovery evidence omits exact container identities")
    checkpoint = {
        "run_id": journal["run_id"],
        "sequence": latest["sequence"],
        "hash": latest["hash"],
        "owner_pid": lock["pid"],
    }
    return checkpoint, expected


def _load_aborted_a2_recovery_checkpoint(path: Path) -> tuple[dict, dict]:
    """Bind fresh read-only evidence to the latest terminal ambiguous A2 run."""
    import hashlib
    import importlib
    import re
    import sys

    raw = path.read_bytes()
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError("aborted A2 recovery evidence is invalid") from error
    journal_evidence = document.get("journal")
    evidence_records = (
        journal_evidence.get("records")
        if isinstance(journal_evidence, dict)
        else None
    )
    resources = document.get("resources")
    mongo = resources.get("mongo") if isinstance(resources, dict) else None
    writer = resources.get("writer") if isinstance(resources, dict) else None
    restart_probe = (
        resources.get("restart_probe") if isinstance(resources, dict) else None
    )
    networks = resources.get("networks") if isinstance(resources, dict) else None
    lock_evidence = document.get("lock")
    if (
        document.get("read_only") is not True
        or document.get("simulated") is not False
        or not isinstance(journal_evidence, dict)
        or not isinstance(journal_evidence.get("run_id"), str)
        or not isinstance(evidence_records, list)
        or len(evidence_records) < 3
        or not isinstance(lock_evidence, dict)
        or lock_evidence.get("state") != "released"
        or type(lock_evidence.get("pid")) is not int
        or lock_evidence["pid"] <= 0
        or not all(
            isinstance(item, dict)
            for item in (mongo, writer, restart_probe, networks)
        )
    ):
        raise RuntimeError("fresh read-only evidence does not identify an aborted A2")

    started, terminal, aborted = evidence_records[-3:]
    run_id = journal_evidence["run_id"]
    valid_hash = lambda item: isinstance(item, str) and re.fullmatch(
        r"[0-9a-f]{64}", item
    )
    interrupted_operation = started.get("operation")
    recover_mongo_completed = any(
        item.get("event") == "operation_completed"
        and item.get("phase") == "mongo_recovered"
        and item.get("operation") == "recover_mongo"
        for item in evidence_records
        if item.get("run_id") == run_id
        and item.get("sequence", -1) < started.get("sequence", -1)
    )
    if (
        any(
            item.get("run_id") != run_id
            or isinstance(item.get("sequence"), bool)
            or not isinstance(item.get("sequence"), int)
            or not valid_hash(item.get("hash"))
            for item in (started, terminal, aborted)
        )
        or terminal["sequence"] != started["sequence"] + 1
        or aborted["sequence"] != terminal["sequence"] + 1
        or terminal.get("previous_hash") != started.get("hash")
        or aborted.get("previous_hash") != terminal.get("hash")
        or started.get("event") != "operation_started"
        or started.get("phase") != "mongo_recovered"
        or interrupted_operation not in {"recover_mongo", "inspect_connections"}
        or terminal.get("event") != "operation_outcome_ambiguous"
        or terminal.get("phase") != started.get("phase")
        or terminal.get("operation") != started.get("operation")
        or (
            interrupted_operation == "recover_mongo"
            and terminal.get("error_type") != "IsolationError"
        )
        or (
            interrupted_operation == "inspect_connections"
            and (
                terminal.get("error_type") != "DockerCommandError"
                or not recover_mongo_completed
            )
        )
        or aborted.get("event") != "run_aborted"
    ):
        raise RuntimeError("fresh evidence checkpoint is not an approved ambiguous A2 abort")

    mounts = mongo.get("mounts")
    writer_ids = {
        "writer": writer.get("id"),
        "restart_probe": restart_probe.get("id"),
    }
    expected_restart_policies = {
        "writer": writer.get("expected_restart_policy"),
        "restart_probe": restart_probe.get("expected_restart_policy"),
    }
    if (
        not isinstance(mongo.get("id"), str)
        or not re.fullmatch(r"[0-9a-f]{12,64}", mongo["id"])
        or any(
            not isinstance(value, str)
            or not re.fullmatch(r"[0-9a-f]{12,64}", value)
            for value in writer_ids.values()
        )
        or not isinstance(mounts, dict)
        or not isinstance(mounts.get("/data/db"), str)
        or not isinstance(mounts.get("/data/configdb"), str)
        or not isinstance(networks, dict)
        or not all(
            isinstance(networks.get(name), str)
            and re.fullmatch(r"[0-9a-f]{64}", networks[name])
            for name in ("writers", "control", "offline", "external")
        )
        or expected_restart_policies
        != {"writer": "unless-stopped", "restart_probe": "unless-stopped"}
    ):
        raise RuntimeError("fresh aborted A2 evidence omits resource fingerprints")

    source = str(MS3_SOURCE.resolve())
    if source not in sys.path:
        sys.path.insert(0, source)
    maintenance = importlib.import_module(
        "src.maintenance.offline_maintenance"
    )
    records = maintenance.read_journal(SHARED_STATE / "offline.journal.jsonl")
    lock_state = maintenance._read_lock_state(
        (SHARED_STATE / "offline.lock").read_bytes()
    )
    checkpoint = {
        "run_id": run_id,
        "sequence": started["sequence"],
        "hash": started["hash"],
        "terminal_sequence": terminal["sequence"],
        "terminal_hash": terminal["hash"],
        "abort_sequence": aborted["sequence"],
        "abort_hash": aborted["hash"],
        "operation": interrupted_operation,
        "error_type": terminal["error_type"],
    }
    if (
        not isinstance(lock_state, dict)
        or lock_state.get("state") != "released"
        or lock_state.get("pid") != lock_evidence["pid"]
        or not records
        or records[-1].get("sequence") != checkpoint["abort_sequence"]
    ):
        raise RuntimeError("current lock or journal differs from fresh aborted A2 evidence")
    checkpoint["owner_pid"] = lock_state["pid"]
    from scripts.b52_recovery import B52AbortedA2Recovery

    B52AbortedA2Recovery._validate_aborted_checkpoint(records, checkpoint)
    evidence_tail = [
        {
            key: record.get(key)
            for key in (
                "sequence",
                "run_id",
                "event",
                "phase",
                "operation",
                "error_type",
                "hash",
                "previous_hash",
            )
        }
        for record in (started, terminal, aborted)
    ]
    current_tail = [
        {
            key: record.get(key)
            for key in (
                "sequence",
                "run_id",
                "event",
                "phase",
                "operation",
                "error_type",
                "hash",
                "previous_hash",
            )
        }
        for record in records[-3:]
    ]
    if evidence_tail != current_tail:
        raise RuntimeError("journal checkpoint does not match fresh recovery evidence")

    expected = {
        "mongo_container_id": mongo["id"],
        "writer_container_ids": writer_ids,
        "network_ids": {
            name: networks[name]
            for name in ("writers", "control", "offline", "external")
        },
        "mongo_data_volume": mounts["/data/db"],
        "mongo_configdb_volume": mounts["/data/configdb"],
        "writer_restart_policies": expected_restart_policies,
        "evidence_sha256": hashlib.sha256(raw).hexdigest(),
    }
    return checkpoint, expected


async def recover_interrupted_b52_a2(
    *,
    evidence_path: Path,
    operator_confirmation: str,
) -> dict:
    """Explicitly restore infrastructure and resolve this stale A2 lock.

    This function is operational and must only be invoked after a human has
    authorized the exact recovery command. It never executes A2 or touches
    MongoDB documents/volumes.
    """
    import importlib
    import sys

    from scripts.b52_recovery import B52InterruptedA2Recovery
    from scripts.mongo_network_isolation import DockerCommandRunner
    from scripts.offline_admin import run_offline_administration

    _bind_dedicated_docker_host()
    evidence_path = Path(evidence_path).resolve()
    checkpoint, expected = _load_interrupted_a2_recovery_evidence(evidence_path)
    source = str(MS3_SOURCE.resolve())
    if source not in sys.path:
        sys.path.insert(0, source)
    maintenance = importlib.import_module(
        "src.maintenance.offline_maintenance"
    )
    source_env = _read_env(STATE / "source.env")
    runner = DockerCommandRunner(
        env={
            **os.environ,
            "DOCKER_HOST": DOCKER_HOST,
            "MONGO_URI": source_env["STAGE6_BACKUP_URI"],
        }
    )
    config = _source_isolation_config()

    async def inspect():
        async def runtime(adapter):
            evidence = await adapter.inspect_interrupted_topology(
                expected=expected
            )
            return {
                "verified": evidence.verified,
                "simulated": evidence.simulated,
                **evidence.details,
            }

        return await run_offline_administration(
            config,
            runner=runner,
            runtime=runtime,
        )

    async def restore(_before):
        async def runtime(adapter):
            evidence = await adapter.restore_interrupted_topology(
                operator_confirmation=(
                    adapter.INTERRUPTED_RECOVERY_CONFIRMATION
                ),
                expected=expected,
            )
            return {
                "verified": evidence.verified,
                "simulated": evidence.simulated,
                **evidence.details,
            }

        return await run_offline_administration(
            config,
            runner=runner,
            runtime=runtime,
        )

    coordinator = B52InterruptedA2Recovery(
        SHARED_STATE / "offline.lock",
        SHARED_STATE / "offline.journal.jsonl",
        read_journal=maintenance.read_journal,
        read_lock_state=maintenance._read_lock_state,
        journal_factory=maintenance.DurableJournal,
        recover_explicitly=maintenance.FileOperatorLock.recover_explicitly,
        phase_mongo_recovered=maintenance.Phase.MONGO_RECOVERED,
        phase_aborted=maintenance.Phase.ABORTED,
        phase_reconcile=maintenance.Phase.RECONCILE,
        lock_recovery_confirmation=(
            maintenance.FileOperatorLock.RECOVERY_CONFIRMATION
        ),
    )
    return await coordinator.execute(
        checkpoint=checkpoint,
        expected=expected,
        operator_confirmation=operator_confirmation,
        inspect=inspect,
        restore=restore,
    )


async def recover_aborted_b52_a2(
    *,
    evidence_path: Path,
    operator_confirmation: str,
) -> dict:
    """Restore topology after the reviewed A2 terminal ambiguity, without retry."""
    import importlib
    import sys

    from scripts.b52_recovery import B52AbortedA2Recovery
    from scripts.mongo_network_isolation import DockerCommandRunner
    from scripts.offline_admin import run_offline_administration

    _bind_dedicated_docker_host()
    evidence_path = Path(evidence_path).resolve()
    checkpoint, expected = _load_aborted_a2_recovery_checkpoint(evidence_path)
    source = str(MS3_SOURCE.resolve())
    if source not in sys.path:
        sys.path.insert(0, source)
    maintenance = importlib.import_module(
        "src.maintenance.offline_maintenance"
    )
    source_env = _read_env(STATE / "source.env")
    runner = DockerCommandRunner(
        env={
            **os.environ,
            "DOCKER_HOST": DOCKER_HOST,
            "MONGO_URI": source_env["STAGE6_BACKUP_URI"],
        }
    )
    config = _source_isolation_config()

    async def inspect():
        async def runtime(adapter):
            evidence = await adapter.inspect_interrupted_topology(
                expected=expected
            )
            return {
                "verified": evidence.verified,
                "simulated": evidence.simulated,
                **evidence.details,
            }

        return await run_offline_administration(
            config,
            runner=runner,
            runtime=runtime,
        )

    async def restore(_before):
        async def runtime(adapter):
            evidence = await adapter.restore_interrupted_topology(
                operator_confirmation=(
                    adapter.INTERRUPTED_RECOVERY_CONFIRMATION
                ),
                expected=expected,
            )
            return {
                "verified": evidence.verified,
                "simulated": evidence.simulated,
                **evidence.details,
            }

        return await run_offline_administration(
            config,
            runner=runner,
            runtime=runtime,
        )

    coordinator = B52AbortedA2Recovery(
        SHARED_STATE / "offline.lock",
        SHARED_STATE / "offline.journal.jsonl",
        read_journal=maintenance.read_journal,
        read_lock_state=maintenance._read_lock_state,
        journal_factory=maintenance.DurableJournal,
        recover_explicitly=maintenance.FileOperatorLock.recover_explicitly,
        operator_lock_factory=maintenance.FileOperatorLock,
        process_exists=B52AbortedA2Recovery._process_exists,
        phase_reconcile=maintenance.Phase.RECONCILE,
        lock_recovery_confirmation=(
            maintenance.FileOperatorLock.RECOVERY_CONFIRMATION
        ),
    )
    return await coordinator.execute_after_abort(
        checkpoint=checkpoint,
        expected=expected,
        operator_confirmation=operator_confirmation,
        inspect=inspect,
        restore=restore,
    )


@dataclass
class B52Operations:
    """Independent A2/A3 invocations plus the composed A4 restore workflow."""

    source_config: dict
    offline_runtime_config: object
    controller_settings: object
    backup_config: object
    runner: object
    restore: object
    target: object

    async def reconcile(
        self,
        *,
        present,
        approve,
        max_inventory_items=1000,
        association_lease_seconds=120,
        client_factory=None,
    ):
        from scripts.offline_admin import run_offline_reconciliation_administration

        return await run_offline_reconciliation_administration(
            self.source_config,
            offline_runtime_config=self.offline_runtime_config,
            controller_settings=self.controller_settings,
            present=present,
            approve=approve,
            max_inventory_items=max_inventory_items,
            association_lease_seconds=association_lease_seconds,
            runner=self.runner,
            client_factory=client_factory,
        )

    async def backup_once(self, *, adapter=None, dump_runner=None, archive_verifier=None):
        from scripts.stage6_operations import run_offline_backup_once

        return await run_offline_backup_once(
            self.source_config,
            offline_runtime_config=self.offline_runtime_config,
            controller_settings=self.controller_settings,
            backup_config=self.backup_config,
            runner=self.runner,
            adapter=adapter,
            dump_runner=dump_runner,
            archive_verifier=archive_verifier,
        )


def _write_evidence(state: Path) -> Path:
    from scripts.stage6_restore_collector import (
        DockerRestorePreflightObserver,
        RestoreLabIdentity,
    )
    env = _read_env(state / "target.env")
    observer = DockerRestorePreflightObserver(
        identity=RestoreLabIdentity(
            source_project=SOURCE_PROJECT,
            target_project=TARGET_PROJECT,
            source_instance_id=INSTANCE_SOURCE,
            target_instance_id=INSTANCE_TARGET,
            source_database="b5_source_data",
        ),
        docker=DOCKER,
    )
    from types import SimpleNamespace

    target = SimpleNamespace(
        uri=env["STAGE6_RESTORE_URI"],
        instance_id=INSTANCE_TARGET,
        source_instance_id=INSTANCE_SOURCE,
        allowlisted_instance_id=INSTANCE_TARGET,
        database="stage6_restore",
        isolated=True,
    )
    observation = observer.collect(target)
    fields = asdict(observation)
    fields["observed_at"] = observation.observed_at.isoformat()
    public = {
        "observed_at": observation.observed_at.isoformat(),
        "verified": observation.verified,
        "simulated": observation.simulated,
        "instance_id": INSTANCE_TARGET,
        "project": TARGET_PROJECT,
        "source_project": SOURCE_PROJECT,
        "observation": fields,
    }
    path = state / f"preflight-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(public, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def build_b52_operations(*, operator_uid=None, operator_gid=None):
    """Compose A2/A3 source operations and A4 restore against this B5.2 lab.

    This only inspects Compose/Docker metadata and constructs runtime objects.
    Reconciliation, backup, restore, validation, and approval remain explicit
    methods on the returned object and are not started by this factory.
    """
    from scripts.mongo_network_isolation import DockerCommandRunner
    from scripts.stage6_operations import build_b5_restore_operations
    from scripts.stage6_restore_collector import RestoreLabIdentity

    _bind_dedicated_docker_host()
    if not (MS3_RUNTIME / "bin" / "python").is_file():
        raise RuntimeError("run prepare-runtime before composing the B5.2 workflow")
    if not PRIVILEGED_NSENTER.is_file():
        raise RuntimeError("run prepare-runtime to create the authorized nsenter wrapper")
    offline_config, controller_settings, backup_config = (
        _b52_runtime_configuration()
    )
    runner = DockerCommandRunner(
        env={
            **os.environ,
            "DOCKER_HOST": DOCKER_HOST,
            "MONGO_URI": backup_config.request.uri,
            "STAGE6_INSPECTOR_URI": _read_env(
                STATE / "source.env"
            )["STAGE6_INSPECTOR_URI"],
        },
        error_evidence_path=SHARED_STATE / "docker-command-error.json",
    )
    env_file = STATE / "target.env"
    context_env = CONTEXT_ENV
    mongo_ids = _compose(
        TARGET_PROJECT,
        env_file,
        "--profile",
        "restore",
        "ps",
        "-q",
        "mongo",
        extra_env_files=(context_env,),
        compose_file=TARGET_COMPOSE,
    ).splitlines()
    context_ids = _compose(
        TARGET_PROJECT,
        env_file,
        "--profile",
        "restore",
        "ps",
        "-q",
        "restore_context",
        extra_env_files=(context_env,),
        compose_file=TARGET_COMPOSE,
    ).splitlines()
    if (
        len(mongo_ids) != 1
        or len(context_ids) != 1
        or not all(
            re.fullmatch(r"[0-9a-fA-F]{12,64}", item)
            for item in (mongo_ids[0], context_ids[0])
        )
    ):
        raise RuntimeError("the existing B5 target/context containers are not uniquely running")
    identity = RestoreLabIdentity(
        source_project=SOURCE_PROJECT,
        target_project=TARGET_PROJECT,
        source_instance_id=INSTANCE_SOURCE,
        target_instance_id=INSTANCE_TARGET,
        source_database="b5_source_data",
    )
    env = _read_env(env_file)
    shared_state = SHARED_STATE
    restore = build_b5_restore_operations(
        identity=identity,
        ms3_source=MS3_SOURCE,
        ms3_revision=MS3_COMMIT,
        context_container_id=context_ids[0],
        mongo_container_id=mongo_ids[0],
        network_name=f"{TARGET_PROJECT}_restore_internal",
        restore_uri=env["STAGE6_RESTORE_URI"],
        validation_uri=env["STAGE6_VALIDATION_URI"],
        backup_root=BACKUP_INPUT,
        expected_backup_database=identity.source_database,
        lock_path=shared_state / "restore.lock",
        evidence_path=shared_state / "restore-evidence.json",
        report_path=shared_state / "validation-report.json",
        audit_journal_path=shared_state / "validation-audit.jsonl",
        python=MS3_RUNTIME / "bin" / "python",
        operator_uid=operator_uid,
        operator_gid=operator_gid,
        nsenter=str(PRIVILEGED_NSENTER),
        setpriv=shutil.which("setpriv") or "/usr/bin/setpriv",
        docker_socket=str(DOCKER_SOCKET),
        docker=DOCKER,
    )
    return B52Operations(
        source_config=_source_isolation_config(),
        offline_runtime_config=offline_config,
        controller_settings=controller_settings,
        backup_config=backup_config,
        runner=runner,
        restore=restore,
        target=build_b52_target(),
    )


def build_b52_target():
    """Return the allowlisted MS3 RestoreTarget without printing its URI."""
    import sys

    source = str(MS3_SOURCE.resolve())
    if source not in sys.path:
        sys.path.insert(0, source)
    module = __import__("src.maintenance.backup_restore", fromlist=["RestoreTarget"])
    env = _read_env(STATE / "target.env")
    return module.RestoreTarget(
        uri=env["STAGE6_RESTORE_URI"],
        database="stage6_restore",
        instance_id=INSTANCE_TARGET,
        allowlisted_instance_id=INSTANCE_TARGET,
        isolated=True,
        source_instance_id=INSTANCE_SOURCE,
    )


def _verify_b52_source_services_running() -> tuple[str, ...]:
    """Read-only readiness check for the full source Compose topology."""
    services = (
        "mongo",
        "writer",
        "restart_probe",
        "external",
        "controller",
        "offline",
    )
    identifiers = []
    for service in services:
        output = _compose(
            SOURCE_PROJECT,
            STATE / "source.env",
            "--profile",
            "controller",
            "--profile",
            "offline",
            "ps",
            "-q",
            service,
            extra_env_files=(CONTEXT_ENV,),
            compose_file=SOURCE_COMPOSE,
        )
        found = [line.strip() for line in output.splitlines() if line.strip()]
        if len(found) != 1 or not re.fullmatch(r"[0-9a-fA-F]{12,64}", found[0]):
            raise RuntimeError(
                f"B5.2 source service {service!r} is not uniquely running"
            )
        identifiers.append(found[0])
    if len(set(identifiers)) != len(services):
        raise RuntimeError("B5.2 source services do not have distinct containers")
    return services


def _write_negative_evidence(state: Path) -> Path:
    from types import SimpleNamespace

    from scripts.stage6_restore_collector import (
        DockerRestorePreflightObserver,
        RestoreLabIdentity,
    )

    env = _read_env(state / "target.env")
    target = SimpleNamespace(
        uri=env["STAGE6_RESTORE_URI"],
        instance_id=INSTANCE_TARGET,
        source_instance_id=INSTANCE_SOURCE,
        allowlisted_instance_id=INSTANCE_TARGET,
        database="stage6_restore",
        isolated=True,
    )
    identity = RestoreLabIdentity(
        source_project=SOURCE_PROJECT,
        target_project=TARGET_PROJECT,
        source_instance_id=INSTANCE_SOURCE,
        target_instance_id=INSTANCE_TARGET,
        source_database="b5_source_data",
    )
    cases = []

    wrong_identity = SimpleNamespace(
        **{
            **vars(target),
            "instance_id": "b5-foreign-restore-target",
            "allowlisted_instance_id": "b5-foreign-restore-target",
        }
    )
    try:
        DockerRestorePreflightObserver(identity=identity).collect(wrong_identity)
    except RuntimeError:
        cases.append(
            {
                "case": "unallowlisted_destination_identity",
                "rejected": True,
                "docker_inspected": False,
            }
        )
    else:
        raise RuntimeError("B5 collector accepted an unallowlisted target")

    foreign_identity = RestoreLabIdentity(
        **{
            **vars(identity),
            "target_project": f"{TARGET_PROJECT}-unexpected",
        }
    )
    try:
        DockerRestorePreflightObserver(identity=foreign_identity).collect(target)
    except RuntimeError:
        cases.append(
            {
                "case": "unexpected_destination_project_inventory",
                "rejected": True,
                "docker_inspected": True,
            }
        )
    else:
        raise RuntimeError("B5 collector accepted an unexpected destination project")

    path = state / f"negative-preflight-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    path.write_text(
        json.dumps(
            {
                "observed_at": datetime.now(timezone.utc).isoformat(),
                "simulated": False,
                "all_rejected": all(case["rejected"] for case in cases),
                "cases": cases,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    path.chmod(0o600)
    return path


def main() -> None:
    _bind_dedicated_docker_host()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "prepare",
            "prepare-runtime",
            "provision",
            "collect",
            "integrate",
            "b52-ready",
            "recover-interrupted-a2",
            "recover-aborted-a2",
        ),
    )
    parser.add_argument("--recovery-evidence", type=Path)
    parser.add_argument("--operator-confirmation")
    args = parser.parse_args()
    action = args.action
    state = None
    if action == "prepare":
        state = prepare()
    elif action == "prepare-runtime":
        prepare()
        print(prepare_runtime())
        state = None
    elif action == "b52-ready":
        operations = build_b52_operations()
        source_services = _verify_b52_source_services_running()
        source_app = operations.offline_runtime_config
        backup_uri = urlsplit(operations.backup_config.request.uri)
        restore_uri = urlsplit(operations.target.uri)
        validation_uri = urlsplit(
            operations.restore.validator_factory.read_only_uri
        )
        print(
            json.dumps(
                {
                    "composed": True,
                    "ms3_revision": MS3_COMMIT,
                    "restore_tools_image": "mongo:8.0.38",
                    "source_project": SOURCE_PROJECT,
                    "target_project": TARGET_PROJECT,
                    "source_instance_id": INSTANCE_SOURCE,
                    "target_instance_id": INSTANCE_TARGET,
                    "source_services_running": list(source_services),
                    "target_services_running": ["mongo", "restore_context"],
                    "source_networks": [
                        "writers",
                        "control",
                        "offline",
                        "external",
                    ],
                    "target_network": f"{TARGET_PROJECT}_restore_internal",
                    "source_identity": {
                        "username": source_app.mongo_username,
                        "host": "mongo",
                        "database": source_app.database_name,
                        "auth_source": source_app.auth_source,
                    },
                    "backup_identity": {
                        "username": backup_uri.username,
                        "host": backup_uri.hostname,
                        "database": backup_uri.path.lstrip("/"),
                        "auth_source": parse_qs(backup_uri.query).get(
                            "authSource", [""]
                        )[0],
                    },
                    "restore_identity": {
                        "username": restore_uri.username,
                        "host": restore_uri.hostname,
                        "database": restore_uri.path.lstrip("/"),
                    },
                    "validation_identity": {
                        "username": validation_uri.username,
                        "host": validation_uri.hostname,
                        "database": validation_uri.path.lstrip("/"),
                    },
                    "state_directory": str(STATE),
                    "backup_directory": str(BACKUP_INPUT),
                    "shared_state_directory": str(SHARED_STATE),
                    "reconciliation_entrypoint": (
                        "B52Operations.reconcile -> "
                        "run_offline_reconciliation_administration"
                    ),
                    "backup_entrypoint": (
                        "B52Operations.backup_once -> run_offline_backup_once"
                    ),
                    "restore_entrypoint": "BackupRestoreWorkflow.restore_backup",
                    "validation_entrypoint": "BackupRestoreWorkflow.validate",
                    "a2_a3_windows_independent": (
                        not hasattr(operations, "window")
                    ),
                    "operation_started": False,
                    "resource_mutations": False,
                    "processing_enabled": False,
                },
                sort_keys=True,
            )
        )
    elif action == "recover-interrupted-a2":
        if args.recovery_evidence is None or not args.operator_confirmation:
            parser.error(
                "recover-interrupted-a2 requires --recovery-evidence and "
                "--operator-confirmation"
            )
        import asyncio

        result = asyncio.run(
            recover_interrupted_b52_a2(
                evidence_path=args.recovery_evidence,
                operator_confirmation=args.operator_confirmation,
            )
        )
        print(json.dumps(result, sort_keys=True))
    elif action == "recover-aborted-a2":
        if args.recovery_evidence is None or not args.operator_confirmation:
            parser.error(
                "recover-aborted-a2 requires --recovery-evidence and "
                "--operator-confirmation"
            )
        import asyncio

        result = asyncio.run(
            recover_aborted_b52_a2(
                evidence_path=args.recovery_evidence,
                operator_confirmation=args.operator_confirmation,
            )
        )
        print(json.dumps(result, sort_keys=True))
    elif action in {"provision", "integrate"}:
        state = provision()
    else:
        state = None
    if action == "collect":
        state = STATE
        if not (state / "manifest.json").is_file():
            raise SystemExit("B5 projects are not prepared")
        print(_write_evidence(state))
    elif action == "integrate":
        print(_write_evidence(state))
        print(_write_negative_evidence(state))
    elif state is not None:
        print(state)


if __name__ == "__main__":
    main()
