from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
CLI_WRAPPER = ROOT / "scripts" / "b52_docker_cli.sh"
PRIVILEGED_WRAPPER = ROOT / "scripts" / "b52_docker_privileged.sh"
URI = "mongodb://probe-user:test-secret@mongo:27017/isolation_lab?authSource=isolation_lab"
INSPECTOR_URI = (
    "mongodb://pdf_mongo_inspector:inspector-secret@mongo:27017/admin"
    "?authSource=admin&directConnection=true"
)
PROJECT = "b52-execution-source-20261203"
CONTAINER_ID = "a" * 64
MONGO_ID = "b" * 64
HOST = "172.28.0.5"


FAKE_DOCKER = r'''#!/usr/bin/python3
import json
import os
import sys

argv = sys.argv[1:]
if argv[:2] == ["--host", "unix:///run/docker-stage6/docker.sock"]:
    argv = argv[2:]
record = __RECORD_PATH__
project = __PROJECT__
container_id = __CONTAINER_ID__
mongo_id = __MONGO_ID__
inspector_uri = __INSPECTOR_URI__
reported_project = __REPORTED_PROJECT__
reported_service = __REPORTED_SERVICE__

def save_exec():
    safe = {
        "has_expected_uri": os.environ.get("MONGO_URI") == __URI__,
        "has_inspector_uri": os.environ.get("MONGO_URI") == inspector_uri,
        "uri_in_argv": any(__URI__ in item for item in argv),
        "inspector_uri_in_argv": any(inspector_uri in item for item in argv),
        "argv": argv,
        "other_secret_in_env": "B52_TEST_OTHER_SECRET" in os.environ,
        "unexpected_env_names": sorted(
            set(os.environ) - {"PATH", "HOME", "DOCKER_HOST", "MONGO_URI", "LC_CTYPE"}
        ),
    }
    with open(record, "w", encoding="utf-8") as stream:
        json.dump(safe, stream)

if argv and argv[0] == "ps":
    # Docker's `ps -q` returns the default 12-character abbreviated ID.
    print(mongo_id[:12])
elif argv and argv[0] == "network":
    print("true|" + project)
elif argv and argv[0] == "inspect":
    fmt = argv[argv.index("--format") + 1]
    inspected = argv[-1]
    if ".IPAddress" in fmt:
        print("172.28.0.5")
    elif ".State.Health.Status" in fmt:
        print(mongo_id + "|" + project + "|mongo|true|healthy")
    elif ".State.Running" in fmt:
        print(inspected + "|" + reported_project + "|" + reported_service + "|true")
    elif ".NetworkSettings.Networks" in fmt:
        print(project + "_offline")
    else:
        raise SystemExit(64)
elif argv and argv[0] == "exec":
    save_exec()
    if "-T" in argv:
        sys.stderr.write("docker exec: unknown flag: -T\n")
        raise SystemExit(125)
    if "census" in argv:
        print('{"ok":true,"kind":"census","scope":"active_operations_only","clients":[]}')
    else:
        print("probe-ok")
else:
    save_exec()
    print("docker-ok")
'''


FAKE_SUDO = '''#!/bin/sh
set -eu
[ "${1-}" = "-n" ] || exit 64
shift
exec "$@"
'''


def _write_executable(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.fixture
def wrapper_harness(tmp_path):
    record = tmp_path / "docker-observation.json"
    fake_docker = _write_executable(
        tmp_path / "docker",
        FAKE_DOCKER.replace("__RECORD_PATH__", repr(str(record)))
        .replace("__PROJECT__", repr(PROJECT))
        .replace("__CONTAINER_ID__", repr(CONTAINER_ID))
        .replace("__MONGO_ID__", repr(MONGO_ID))
        .replace("__INSPECTOR_URI__", repr(INSPECTOR_URI))
        .replace("__REPORTED_PROJECT__", repr(PROJECT))
        .replace("__REPORTED_SERVICE__", repr("offline"))
        .replace("__URI__", repr(URI)),
    )
    fake_sudo = _write_executable(tmp_path / "sudo", FAKE_SUDO)
    privileged = _write_executable(
        tmp_path / "pdfinfra-b52-docker",
        PRIVILEGED_WRAPPER.read_text(encoding="utf-8")
        .replace("/usr/bin/docker", str(fake_docker)),
    )
    cli = _write_executable(
        tmp_path / "docker-cli",
        CLI_WRAPPER.read_text(encoding="utf-8")
        .replace("/usr/bin/sudo", str(fake_sudo))
        .replace("/usr/local/libexec/pdfinfra-b52-docker", str(privileged)),
    )
    return cli, record


def _invoke(cli: Path, *args: str, mongo_uri: str | None = URI):
    env = {"PATH": os.environ.get("PATH", ""), "B52_TEST_OTHER_SECRET": "must-not-pass"}
    if mongo_uri is not None:
        env["MONGO_URI"] = mongo_uri
    return subprocess.run(
        [str(cli), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )


def test_offline_probe_passes_only_uri_through_minimal_environment(wrapper_harness):
    cli, record = wrapper_harness

    result = _invoke(
        cli,
        "exec",
        "--env",
        "MONGO_URI",
        CONTAINER_ID,
        "python",
        "/lab/probe.py",
        "once",
        "ping",
        "recovery-ready-a1b2c3d4",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "probe-ok"
    observation = json.loads(record.read_text(encoding="utf-8"))
    assert observation == {
        "has_expected_uri": True,
        "has_inspector_uri": False,
        "uri_in_argv": False,
        "inspector_uri_in_argv": False,
        "argv": [
            "exec",
            "--env",
            "MONGO_URI",
            CONTAINER_ID,
            "python",
            "/lab/probe.py",
            "once",
            "ping",
            "recovery-ready-a1b2c3d4",
        ],
        "other_secret_in_env": False,
        "unexpected_env_names": [],
    }
    assert URI not in result.stdout
    assert URI not in result.stderr


def test_census_uses_inspector_uri_and_only_allowlisted_census_argv(wrapper_harness):
    cli, record = wrapper_harness
    result = subprocess.run(
        [
            str(cli),
            "exec",
            "--env",
            "MONGO_URI",
            CONTAINER_ID,
            "python",
            "/lab/probe.py",
            "once",
            "census",
            "census-a1b2c3d4",
        ],
        env={
            "PATH": os.environ.get("PATH", ""),
            "STAGE6_INSPECTOR_URI": INSPECTOR_URI,
            "MONGO_URI": URI,
            "B52_TEST_OTHER_SECRET": "must-not-pass",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 0, result.stderr
    observation = json.loads(record.read_text(encoding="utf-8"))
    assert observation["has_inspector_uri"] is True
    assert observation["has_expected_uri"] is False
    assert observation["inspector_uri_in_argv"] is False
    assert observation["uri_in_argv"] is False
    assert observation["unexpected_env_names"] == []
    assert observation["argv"] == [
        "exec",
        "--env",
        "MONGO_URI",
        CONTAINER_ID,
        "python",
        "/lab/probe.py",
        "once",
        "census",
        "census-a1b2c3d4",
    ]
    assert INSPECTOR_URI not in result.stdout + result.stderr


def test_legacy_compose_exec_t_form_is_rejected_before_docker(wrapper_harness):
    cli, record = wrapper_harness

    result = _invoke(
        cli,
        "exec",
        "-T",
        "--env",
        "MONGO_URI",
        CONTAINER_ID,
        "python",
        "/lab/probe.py",
        "once",
        "ping",
        "legacy-compose-exec-a1b2c3d4",
    )

    assert result.returncode == 64
    assert not record.exists()
    assert URI not in result.stdout + result.stderr


def test_offline_probe_host_must_match_preflight_mongo_ip(wrapper_harness):
    cli, record = wrapper_harness

    result = _invoke(
        cli,
        "exec",
        "--env",
        "MONGO_URI",
        CONTAINER_ID,
        "python",
        "/lab/probe.py",
        "once",
        "ping",
        "offline-ip-a1b2c3d4",
        "172.28.0.99",
    )

    assert result.returncode != 0
    assert not record.exists()
    assert URI not in result.stdout + result.stderr


def test_offline_probe_accepts_verified_mongo_ip(wrapper_harness):
    cli, record = wrapper_harness

    result = _invoke(
        cli,
        "exec",
        "--env",
        "MONGO_URI",
        CONTAINER_ID,
        "python",
        "/lab/probe.py",
        "once",
        "ping",
        "offline-ip-a1b2c3d4",
        HOST,
    )

    assert result.returncode == 0, result.stderr
    observation = json.loads(record.read_text(encoding="utf-8"))
    assert observation["has_expected_uri"] is True
    assert observation["uri_in_argv"] is False


def test_missing_uri_fails_closed_before_sudo(wrapper_harness):
    cli, record = wrapper_harness

    result = _invoke(
        cli,
        "exec",
        "--env",
        "MONGO_URI",
        CONTAINER_ID,
        "python",
        "/lab/probe.py",
        "once",
        "ping",
        "recovery-ready-a1b2c3d4",
        mongo_uri=None,
    )

    assert result.returncode == 64
    assert not record.exists()
    assert URI not in result.stdout + result.stderr


def test_mongorestore_container_config_flag_is_allowed_only_after_image(
    wrapper_harness,
):
    cli, record = wrapper_harness

    result = _invoke(
        cli,
        "create",
        "--name",
        "pdf-mongorestore-test",
        "--network",
        f"container:{CONTAINER_ID}",
        "--mount",
        "type=bind,src=/private/restore.yaml,dst=/run/restore.yaml,readonly",
        "--mount",
        "type=bind,src=/private/archive.archive,dst=/run/restore.archive,readonly",
        "--user",
        "1000:1000",
        "--pull=never",
        "mongo:8.0.38",
        "mongorestore",
        "--config",
        "/run/restore.yaml",
        "--archive=/run/restore.archive",
        "--stopOnError",
        "--nsInclude",
        "b5_source_data.fs.files",
    )

    assert result.returncode == 0, result.stderr
    assert record.exists()
    accepted_record = record.read_bytes()

    rejected = _invoke(cli, "compose", "--config", "/tmp/docker-config", "ps")
    assert rejected.returncode == 64
    assert URI not in rejected.stdout + rejected.stderr

    missing_read_only_mount = _invoke(
        cli,
        "create",
        "mongo:8.0.38",
        "mongorestore",
        "--config",
        "/run/restore.yaml",
    )
    assert missing_read_only_mount.returncode == 64
    assert record.read_bytes() == accepted_record

    inline_config = _invoke(cli, "create", "mongo:8.0.38", "mongorestore",
                            "--config=/run/restore.yaml")
    assert inline_config.returncode == 64


def test_probe_wrapper_rejects_unapproved_command(wrapper_harness):
    cli, record = wrapper_harness

    result = _invoke(
        cli,
        "exec",
        "-T",
        "--env",
        "MONGO_URI",
        CONTAINER_ID,
        "python",
        "/etc/passwd",
        "once",
        "ping",
        "recovery-ready-a1b2c3d4",
    )

    assert result.returncode == 64
    assert not record.exists()
    assert URI not in result.stdout + result.stderr


def test_probe_wrapper_rejects_wrong_container_project(wrapper_harness, tmp_path):
    cli, record = wrapper_harness
    privileged_source = PRIVILEGED_WRAPPER.read_text(encoding="utf-8")
    fake_docker_source = FAKE_DOCKER.replace("__RECORD_PATH__", repr(str(record)))
    fake_docker_source = (
        fake_docker_source.replace("__PROJECT__", repr(PROJECT))
        .replace("__CONTAINER_ID__", repr(CONTAINER_ID))
        .replace("__MONGO_ID__", repr(MONGO_ID))
        .replace("__INSPECTOR_URI__", repr(INSPECTOR_URI))
        .replace("__REPORTED_PROJECT__", repr("unapproved-project"))
        .replace("__REPORTED_SERVICE__", repr("offline"))
        .replace("__URI__", repr(URI))
    )
    fake_docker = _write_executable(tmp_path / "wrong-project-docker", fake_docker_source)
    fake_sudo = _write_executable(tmp_path / "wrong-project-sudo", FAKE_SUDO)
    privileged = _write_executable(
        tmp_path / "wrong-project-privileged",
        privileged_source.replace("/usr/bin/docker", str(fake_docker)),
    )
    wrong_cli = _write_executable(
        tmp_path / "wrong-project-cli",
        CLI_WRAPPER.read_text(encoding="utf-8")
        .replace("/usr/bin/sudo", str(fake_sudo))
        .replace("/usr/local/libexec/pdfinfra-b52-docker", str(privileged)),
    )

    result = _invoke(
        wrong_cli,
        "exec",
        "--env",
        "MONGO_URI",
        CONTAINER_ID,
        "python",
        "/lab/probe.py",
        "once",
        "ping",
        "recovery-ready-a1b2c3d4",
    )

    assert result.returncode == 64
    assert not record.exists()
    assert URI not in result.stdout + result.stderr


def test_normal_docker_commands_keep_uri_and_other_env_out(wrapper_harness):
    cli, record = wrapper_harness

    result = _invoke(cli, "image", "inspect", "mongo:8.0.38")

    assert result.returncode == 0
    observation = json.loads(record.read_text(encoding="utf-8"))
    assert observation == {
        "has_expected_uri": False,
        "has_inspector_uri": False,
        "uri_in_argv": False,
        "inspector_uri_in_argv": False,
        "argv": ["image", "inspect", "mongo:8.0.38"],
        "other_secret_in_env": False,
        "unexpected_env_names": [],
    }
