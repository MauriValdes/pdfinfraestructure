"""Create and retain the two explicitly named B5 restore integration projects."""

from __future__ import annotations

import argparse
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
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "tests" / "mongo_restore_b5" / "compose.yml"
ROLE_MATRIX = ROOT / "tests" / "mongo_privileges" / "roles.json"
SOURCE_PROJECT = "b5-1-restore-source-20261202"
TARGET_PROJECT = "b5-1-restore-target-20261202"
INSTANCE_SOURCE = "b5-1-source-mongo-20261202"
INSTANCE_TARGET = "b5-1-restore-mongo-20261202"
DOCKER = "/snap/bin/docker"
STATE = Path.home() / ".local" / "share" / "pdfinfraestructure" / "b5-1"
MS3_COMMIT = "8fa37e1649d07cb830938c8eaed396ea1df645a4"
MS3_CHECKOUT = ROOT.parent / "pdfcrudservice"
MS3_SOURCE = STATE / f"ms3-{MS3_COMMIT[:7]}"
MS3_RUNTIME = STATE / "ms3-runtime"
BACKUP_INPUT = STATE / "backup-input"
SHARED_STATE = STATE / "shared-state"
CONTEXT_ENV = STATE / "context.env"
TOOLS = STATE / "tools"
PRIVILEGED_NSENTER = TOOLS / "nsenter-authorized"


def _run(
    argv: list[str], *, timeout: int = 180, env: dict[str, str] | None = None
) -> str:
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"B5 command failed ({type(error).__name__})") from error
    if result.returncode:
        raise RuntimeError(
            f"B5 command failed (exit {result.returncode}); "
            "diagnostics withheld to avoid disclosing lab configuration"
        )
    return result.stdout.strip()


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
    socket = Path("/var/run/docker.sock")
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
                "from src.maintenance import restore_validation_context"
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
        f"#!/bin/sh\nexec {sudo} {nsenter} \"$@\"\n",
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
    database = identity["restore_database"]
    uri = lambda user: (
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
        "STAGE6_RESTORE_URI": uri("pdf_mongo_restore"),
        "STAGE6_VALIDATION_URI": uri("pdf_mongo_restore_validation"),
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
            "compose_file": str(COMPOSE),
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
            str(COMPOSE.parent),
            "-p",
            project,
            "-f",
            str(COMPOSE),
            *args,
        ],
        timeout=timeout,
    )


def provision() -> Path:
    state = prepare()
    _compose(
        SOURCE_PROJECT,
        state / "source.env",
        "up",
        "-d",
        "--wait",
        "mongo",
        extra_env_files=(CONTEXT_ENV,),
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
    )
    return state


def _read_env(path: Path) -> dict[str, str]:
    return {
        key: value
        for line in path.read_text(encoding="utf-8").splitlines()
        if "=" in line
        for key, value in [line.split("=", 1)]
    }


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
    """Build MS3's real restore workflow against the already-running B5 target."""
    from scripts.stage6_operations import build_b5_restore_operations
    from scripts.stage6_restore_collector import RestoreLabIdentity

    if not (MS3_RUNTIME / "bin" / "python").is_file():
        raise RuntimeError("run prepare-runtime before composing the B5.2 workflow")
    if not PRIVILEGED_NSENTER.is_file():
        raise RuntimeError("run prepare-runtime to create the authorized nsenter wrapper")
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
    return build_b5_restore_operations(
        identity=identity,
        ms3_source=MS3_SOURCE,
        ms3_revision=MS3_COMMIT,
        context_container_id=context_ids[0],
        mongo_container_id=mongo_ids[0],
        network_name=f"{TARGET_PROJECT}_default",
        restore_uri=env["STAGE6_RESTORE_URI"],
        validation_uri=env["STAGE6_VALIDATION_URI"],
        backup_root=BACKUP_INPUT,
        lock_path=shared_state / "restore.lock",
        evidence_path=shared_state / "restore-evidence.json",
        report_path=shared_state / "validation-report.json",
        audit_journal_path=shared_state / "validation-audit.jsonl",
        python=MS3_RUNTIME / "bin" / "python",
        operator_uid=operator_uid,
        operator_gid=operator_gid,
        nsenter=str(PRIVILEGED_NSENTER),
        setpriv=shutil.which("setpriv") or "/usr/bin/setpriv",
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
        ),
    )
    action = parser.parse_args().action
    if action == "prepare":
        state = prepare()
    elif action == "prepare-runtime":
        prepare()
        print(prepare_runtime())
        state = None
    elif action == "b52-ready":
        state = None
        build_b52_operations()
        print(
            json.dumps(
                {
                    "composed": True,
                    "ms3_revision": MS3_COMMIT,
                    "restore_tools_image": "mongo:8.0.38",
                    "restore_entrypoint": "BackupRestoreWorkflow.restore_backup",
                    "validation_entrypoint": "BackupRestoreWorkflow.validate",
                    "processing_enabled": False,
                },
                sort_keys=True,
            )
        )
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
