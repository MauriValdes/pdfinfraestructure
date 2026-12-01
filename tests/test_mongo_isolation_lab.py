"""Disposable Docker experiment for the effective MongoDB writer quarantine."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from scripts.mongo_network_isolation import (
    DockerCommandRunner,
    IsolationTarget,
    MongoNetworkIsolationAdapter,
)

LAB = Path(__file__).parent / "mongo_isolation"
COMPOSE = LAB / "compose.yml"
LABEL = "com.pdfinfra.mongo-isolation-lab"


class Docker:
    def __init__(self, project: str, env: dict[str, str]):
        self.project = project
        self.env = env

    def run(self, *args: str, timeout: int = 30, check: bool = True) -> str:
        command = [
            "docker", "compose", "--project-directory", str(LAB),
            "-p", self.project, "-f", str(COMPOSE), *args,
        ]
        result = subprocess.run(
            command, cwd=LAB, env=self.env, text=True, encoding="utf-8", errors="replace", capture_output=True,
            timeout=timeout, check=False,
        )
        if check and result.returncode:
            raise AssertionError(
                f"Docker Compose failed ({result.returncode}): {args[0]}; "
                f"{result.stderr[-500:]}"
            )
        return (result.stdout or "").strip()

    def exec(self, service: str, *args: str, timeout: int = 15) -> str:
        return self.run("exec", "-T", service, *args, timeout=timeout)

    def inspect(self, service: str) -> dict:
        output = subprocess.run(
            ["docker", "inspect", f"{self.project}-{service}-1"],
            env=self.env, text=True, encoding="utf-8", errors="replace",
            capture_output=True, timeout=10, check=True,
        ).stdout
        return json.loads(output)[0]

    def network_disconnect(self, network: str, service: str) -> None:
        self._network("disconnect", network, service)

    def network_connect(self, network: str, service: str) -> None:
        self._network("connect", network, service)

    def _network(self, action: str, network: str, service: str) -> None:
        container_id = self.inspect(service)["Id"]
        alias = ["--alias", service] if action == "connect" else []
        subprocess.run(
            ["docker", "network", action, *([] if action == "connect" else ["-f"]), *alias,
             f"{self.project}_{network}", container_id],
            env=self.env, text=True, encoding="utf-8", errors="replace",
            capture_output=True, timeout=10, check=True,
        )


class PersistentWriter:
    def __init__(self, docker: Docker):
        self.docker = docker
        response = docker.exec("writer", "python", "/lab/probe.py", "ctl", "ping", "ready", timeout=15)
        assert json.loads(response)["ok"] is True, "writer did not establish its MongoDB session"

    def probe(self, operation: str, label: str) -> dict:
        response = self.docker.exec(
            "writer", "python", "/lab/probe.py", "ctl", operation, label, timeout=12
        )
        return json.loads(response)


def _project_resources(project: str) -> dict[str, list[str]]:
    def ids(*command: str) -> list[str]:
        result = subprocess.run(
            ["docker", *command, "--filter",
             f"label=com.docker.compose.project={project}"],
            text=True, encoding="utf-8", errors="replace", capture_output=True,
            timeout=10, check=True,
        )
        return [line for line in result.stdout.splitlines() if line]

    return {
        "containers": ids("ps", "-aq"),
        "networks": ids("network", "ls", "-q"),
        "volumes": ids("volume", "ls", "-q"),
    }


def _assert_no_name_collision(project: str) -> None:
    assert not any(_project_resources(project).values()), (
        "refusing to use an existing Compose project"
    )


def _check_networks(docker: Docker, service: str) -> set[str]:
    return set(docker.inspect(service)["NetworkSettings"]["Networks"])


def _assert_connectivity_denied(response: dict, source: str, label: str) -> None:
    assert response.get("ok") is False and response.get("kind") == "connectivity_denied", (
        f"{source} probe {label} must fail specifically due to network connectivity; "
        f"got kind={response.get('kind')}, error={response.get('error')}"
    )
    assert response["error"] in {
        "AutoReconnect",
        "ConnectionFailure",
        "NetworkTimeout",
        "ServerSelectionTimeoutError",
    }, f"{source} probe returned an unrecognized connectivity error"


def _assert_connection_denied(
    docker: Docker,
    service: str,
    label: str,
    *,
    operation: str = "write",
    host: str | None = None,
) -> None:
    args = ["python", "/lab/probe.py", "once", operation, label]
    if host is not None:
        args.append(host)
    response = json.loads(docker.exec(service, *args, timeout=12))
    _assert_connectivity_denied(response, service, label)


def _assert_write_state(docker: Docker, service: str, label: str, *, present: bool) -> None:
    operation = "verify-present" if present else "verify-absent"
    response = json.loads(
        docker.exec(service, "python", "/lab/probe.py", "verify", operation, label)
    )
    assert response == {
        "ok": True,
        "kind": "verified",
        "count": 1 if present else 0,
    }, f"unexpected durable probe-write state for {label}: {response}"


def _mongo_network_ip(mongo: dict, project: str, network: str) -> str:
    network_state = mongo["NetworkSettings"]["Networks"][f"{project}_{network}"]
    address = network_state["IPAddress"]
    assert address, f"MongoDB has no captured IP on network {network}"
    return address


def _lab_adapter(project: str, env: dict[str, str]) -> MongoNetworkIsolationAdapter:
    target = IsolationTarget(
        project=project,
        project_directory=LAB,
        compose_file=COMPOSE,
        mongo_service="mongo",
        mongo_volume="mongo_data",
        writer_network="writers",
        controller_network="control",
        offline_network="offline",
        external_network="external",
        writer_services=("writer", "restart_probe"),
        external_services=("external",),
        controller_service="controller",
        offline_service="offline",
        probe_command=("python", "/lab/probe.py"),
        persistent_probe_services=("writer", "restart_probe"),
        mongo_auxiliary_volume_mounts=("/data/configdb",),
        compose_profiles=("controller", "offline"),
        operation_timeout_seconds=15,
    )
    return MongoNetworkIsolationAdapter(
        target, runner=DockerCommandRunner(env=env)
    )


@pytest.mark.mongo_isolation
def test_effective_mongo_writer_quarantine():
    if os.environ.get("PDF_MONGO_ISOLATION_LAB") != "1":
        pytest.skip("run the disposable Docker experiment with PDF_MONGO_ISOLATION_LAB=1")
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI is not installed")
    engine = subprocess.run(
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        text=True, encoding="utf-8", errors="replace", capture_output=True,
        timeout=10, check=False,
    )
    if engine.returncode:
        pytest.skip("Docker Engine is unavailable")

    project = f"pdfinfra-isolation-{os.getpid()}-{secrets.token_hex(5)}".lower()
    env = {
        **os.environ,
        "LAB_ROOT_PASSWORD": secrets.token_hex(24),
        "LAB_WRITER_PASSWORD": secrets.token_hex(24),
        "LAB_OFFLINE_PASSWORD": secrets.token_hex(24),
    }
    docker = Docker(project, env)
    owns_project = False
    token = secrets.token_hex(6)
    positive_writes = {
        f"positive-writer-before-{token}",
        f"positive-controller-before-{token}",
        f"positive-offline-{token}",
    }
    denied_writes: list[str] = []
    writer: PersistentWriter | None = None
    try:
        _assert_no_name_collision(project)
        docker.run("config", "--quiet")
        owns_project = True
        docker.run(
            "up", "-d", "--build", "--wait",
            "mongo", "writer", "restart_probe", "external", timeout=180,
        )
        docker.run("--profile", "controller", "up", "-d", "--wait", "controller", timeout=120)
        # Provision the dedicated network/container before quarantine; keep the offline probe stopped.
        docker.run("--profile", "offline", "create", "offline", timeout=120)

        mongo = docker.inspect("mongo")
        previous_writer_ip = _mongo_network_ip(mongo, project, "writers")
        previous_control_ip = _mongo_network_ip(mongo, project, "control")
        assert mongo["NetworkSettings"]["Ports"]["27017/tcp"] is None
        assert mongo["HostConfig"]["RestartPolicy"]["Name"] == "no"
        assert docker.inspect("writer")["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped"
        assert docker.inspect("restart_probe")["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped"
        assert _check_networks(docker, "mongo") == {f"{project}_writers", f"{project}_control"}
        assert _check_networks(docker, "writer") == {f"{project}_writers"}
        assert _check_networks(docker, "restart_probe") == {f"{project}_writers"}
        assert _check_networks(docker, "controller") == {f"{project}_control"}
        assert _check_networks(docker, "external") == {f"{project}_external"}

        writer = PersistentWriter(docker)
        writer_positive = f"positive-writer-before-{token}"
        assert writer.probe("write", writer_positive)["kind"] == "written"
        control_write = json.loads(
            docker.exec(
                "controller", "python", "/lab/probe.py", "once", "write",
                f"positive-controller-before-{token}",
            )
        )
        assert control_write["ok"] is True and control_write["kind"] == "written"
        assert control_write["inserted_id"]

        adapter = _lab_adapter(project, env)
        preflight = asyncio.run(adapter.preflight())
        assert preflight.operation == "preflight" and preflight.verified is True
        assert preflight.details["mongo_ips"]["writers"] == previous_writer_ip
        assert preflight.details["mongo_ips"]["control"] == previous_control_ip
        quarantine = asyncio.run(adapter.quarantine_network())
        assert quarantine.details["all_writer_routes_blocked"] is True
        assert quarantine.details["existing_sessions_blocked"] is True
        assert quarantine.details["external_writers_enumerated"] is True
        assert asyncio.run(adapter.control_restarts()).details["writer_restarts_disabled"] is True
        quarantined_mongo = docker.inspect("mongo")
        assert _check_networks(docker, "mongo") == {f"{project}_control"}
        assert _mongo_network_ip(quarantined_mongo, project, "control") == previous_control_ip
        assert docker.inspect("restart_probe")["HostConfig"]["RestartPolicy"]["Name"] == "no"

        # Existing pooled session, fresh hostname clients, and direct-IP paths.
        persistent_label = f"denied-writer-persistent-quarantine-{token}"
        denied_writes.append(persistent_label)
        _assert_connectivity_denied(
            writer.probe("write", persistent_label), "persistent writer", persistent_label
        )
        quarantine_targets = (
            ("writer", previous_writer_ip),
            ("writer", previous_control_ip),
            ("external", previous_writer_ip),
            ("external", previous_control_ip),
        )
        for service in ("writer", "external"):
            label = f"denied-{service}-hostname-quarantine-{token}"
            denied_writes.append(label)
            _assert_connection_denied(docker, service, label)
        for service, address in quarantine_targets:
            label = f"denied-{service}-ip-{address.replace('.', '-')}-quarantine-{token}"
            denied_writes.append(label)
            _assert_connection_denied(docker, service, label, host=address)
        assert json.loads(
            docker.exec("controller", "python", "/lab/probe.py", "once", "ping")
        )["ok"] is True
        for label in denied_writes:
            _assert_write_state(docker, "controller", label, present=False)
        for label in positive_writes - {f"positive-offline-{token}"}:
            _assert_write_state(docker, "controller", label, present=True)

        transition = asyncio.run(adapter.transition_to_offline())
        assert transition.details["offline_network_internal"] is True
        assert transition.details["controller_route_removed"] is True
        assert _check_networks(docker, "mongo") == {f"{project}_offline"}
        assert _check_networks(docker, "offline") == {f"{project}_offline"}
        offline_mongo = docker.inspect("mongo")
        offline_ip = _mongo_network_ip(offline_mongo, project, "offline")
        assert _check_networks(docker, "writer") == {f"{project}_writers"}

        # Keep the persistent writer service alive and probe it again in this phase.
        offline_persistent_label = f"denied-writer-persistent-offline-{token}"
        denied_writes.append(offline_persistent_label)
        _assert_connectivity_denied(
            writer.probe("write", offline_persistent_label), "persistent writer", offline_persistent_label
        )
        offline_targets = (
            ("writer", offline_ip),
            ("writer", previous_writer_ip),
            ("writer", previous_control_ip),
            ("external", offline_ip),
            ("external", previous_writer_ip),
            ("external", previous_control_ip),
        )
        for service in ("writer", "external"):
            label = f"denied-{service}-hostname-offline-{token}"
            denied_writes.append(label)
            _assert_connection_denied(docker, service, label)
        for service, address in offline_targets:
            label = f"denied-{service}-ip-{address.replace('.', '-')}-offline-{token}"
            denied_writes.append(label)
            _assert_connection_denied(docker, service, label, host=address)

        offline_write = json.loads(
            docker.exec(
                "offline", "python", "/lab/probe.py", "once", "write",
                f"positive-offline-{token}",
            )
        )
        assert offline_write["ok"] is True, (
            f"offline allowlist probe must succeed: {offline_write.get('error')}: "
            f"{offline_write.get('detail')}"
        )
        assert offline_write["kind"] == "written" and offline_write["inserted_id"]
        _assert_connection_denied(
            docker, "controller", f"denied-controller-ping-offline-{token}", operation="ping"
        )
        for label in denied_writes:
            _assert_write_state(docker, "offline", label, present=False)
        _assert_write_state(docker, "offline", writer_positive, present=True)
        _assert_write_state(docker, "offline", f"positive-controller-before-{token}", present=True)
        _assert_write_state(docker, "offline", f"positive-offline-{token}", present=True)
        allowed_evidence = asyncio.run(adapter.probe_offline_allowed())
        assert allowed_evidence.details["connection_allowed"] is True
        denied_evidence = asyncio.run(adapter.probe_writer_denied())
        assert denied_evidence.details["connection_denied"] is True
        assert denied_evidence.details["controller_denied_during_offline"] is True

        # Simulate a restart-policy test after isolation probes are complete;
        # Docker removes stopped containers from network membership.
        subprocess.run(
            ["docker", "kill", docker.inspect("restart_probe")["Id"]],
            env=env, text=True, encoding="utf-8", errors="replace",
            capture_output=True, timeout=10, check=True,
        )
        assert docker.inspect("restart_probe")["State"]["Status"] == "exited"
        time.sleep(2)
        assert docker.inspect("restart_probe")["State"]["Status"] == "exited"
        assert docker.inspect("restart_probe")["HostConfig"]["RestartPolicy"]["Name"] == "no"

        mongo = docker.inspect("mongo")
        assert mongo["NetworkSettings"]["Ports"]["27017/tcp"] is None
        assert set(mongo["NetworkSettings"]["Networks"]) == {f"{project}_offline"}
        assert mongo["HostConfig"]["RestartPolicy"]["Name"] == "no"
    finally:
        if owns_project:
            before = _project_resources(project)
            for container_id in before["containers"]:
                labels = json.loads(subprocess.run(
                    ["docker", "inspect", "--format", "{{json .Config.Labels}}", container_id],
                    text=True, encoding="utf-8", errors="replace", capture_output=True,
                    timeout=10, check=True,
                ).stdout)
                assert labels.get("com.docker.compose.project") == project
                assert labels.get(LABEL) == "true"
            for network_id in before["networks"]:
                labels = json.loads(subprocess.run(
                    ["docker", "network", "inspect", "--format", "{{json .Labels}}", network_id],
                    text=True, encoding="utf-8", errors="replace", capture_output=True,
                    timeout=10, check=True,
                ).stdout)
                assert labels.get("com.docker.compose.project") == project
            for volume_name in before["volumes"]:
                labels = json.loads(subprocess.run(
                    ["docker", "volume", "inspect", "--format", "{{json .Labels}}", volume_name],
                    text=True, encoding="utf-8", errors="replace", capture_output=True,
                    timeout=10, check=True,
                ).stdout)
                assert labels.get("com.docker.compose.project") == project
            docker.run(
                "--profile", "controller", "--profile", "offline",
                "down", "--volumes", "--remove-orphans", timeout=60,
            )
            assert not any(_project_resources(project).values()), (
                "owned Compose resources remain after cleanup"
            )
