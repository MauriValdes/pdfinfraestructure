"""Pruebas unitarias locales de identidad runtime Docker/Mongo simulada."""

from dataclasses import replace
import json
import subprocess

import pytest

from tests.http_test_config import load_http_test_config
from tests import runtime_validation
from tests.runtime_validation import (
    ContainerSnapshot,
    DockerSnapshot,
    MountSnapshot,
    MongoSnapshot,
    NetworkAttachment,
    NetworkSnapshot,
    RuntimeValidationError,
    VolumeSnapshot,
    collect_docker_snapshot,
    run_read_only_command,
    validate_docker_snapshot,
    validate_mongo_snapshot,
    validate_runtime_snapshots,
)


pytestmark = [pytest.mark.local, pytest.mark.security]

COMPOSE_CONTENT = """\
name: pdf-http-test
services:
  gateway-service:
    ports:
      - "127.0.0.1:${HTTP_TEST_HOST_PORT:-18080}:8000"
  crud-service:
    environment:
      MONGO_DB_DEV: pdf_database_test
  db: {}
"""


def _config(tmp_path):
    compose = tmp_path / "docker-compose.http-test.yml"
    compose.write_text(COMPOSE_CONTENT, encoding="utf-8")
    return load_http_test_config(
        {
            "PDF_HTTP_TESTS": "1",
            "HTTP_TEST_HOST_PORT": "18080",
        },
        root=tmp_path,
    )


def _container(config, service, identifier, *, networks, ports=None, mounts=()):
    return ContainerSnapshot(
        container_id=identifier,
        labels={
            "com.docker.compose.project": "pdf-http-test",
            "com.docker.compose.service": service,
            "com.docker.compose.project.config_files": str(config.compose_file),
            "com.docker.compose.project.working_dir": str(config.compose_file.parent),
        },
        state="running",
        ports=ports or {},
        networks=networks,
        mounts=tuple(mounts),
        hostname=identifier[:12],
    )


def _snapshots(config):
    app_name = "pdf-http-test_app_net"
    db_name = "pdf-http-test_db_net"
    gateway = _container(
        config,
        "gateway-service",
        "gateway-id-1",
        networks={
            app_name: NetworkAttachment(
                aliases=("gateway-service",), ip_address="172.30.0.2"
            )
        },
        ports={
            "8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18080"}]
        },
    )
    crud = _container(
        config,
        "crud-service",
        "crud-id-1",
        networks={
            app_name: NetworkAttachment(
                aliases=("crud-service",), ip_address="172.30.0.3"
            ),
            db_name: NetworkAttachment(
                aliases=("crud-service",), ip_address="172.31.0.3"
            ),
        },
        ports={"8000/tcp": None},
    )
    db = _container(
        config,
        "db",
        "db-id-1",
        networks={
            db_name: NetworkAttachment(
                aliases=("db",), ip_address="172.31.0.2"
            )
        },
        ports={"27017/tcp": None},
        mounts=(
            MountSnapshot("volume", "pdf-http-test_mongo_data", "/data/db", True),
            MountSnapshot(
                "volume",
                "807f07622c6d9a7763f29f20dfb73f0b1403a245295b89c831cf0dd2b25ffc84",
                "/data/configdb",
                True,
            ),
            MountSnapshot(
                "bind",
                "",
                "/opt/provision_mongo_users.js",
                False,
                str(config.compose_file.parent / "scripts" / "provision_mongo_users.js"),
            ),
        ),
    )
    docker = DockerSnapshot(
        containers=(gateway, crud, db),
        networks=(
            NetworkSnapshot(
                app_name,
                {
                    "com.docker.compose.project": "pdf-http-test",
                    "com.docker.compose.network": "app_net",
                },
                internal=False,
                container_ids=("gateway-id-1", "crud-id-1"),
            ),
            NetworkSnapshot(
                db_name,
                {
                    "com.docker.compose.project": "pdf-http-test",
                    "com.docker.compose.network": "db_net",
                },
                internal=True,
                container_ids=("crud-id-1", "db-id-1"),
            ),
        ),
        volumes=(
            VolumeSnapshot(
                "pdf-http-test_mongo_data",
                {
                "com.docker.compose.project": "pdf-http-test",
                "com.docker.compose.volume": "mongo_data",
                "com.docker.compose.config-hash": (
                    "09fa1aea019bcb6dede75912e0f21c0514407edb31d0e3abe19e8f286230d705"
                ),
                "com.docker.compose.version": "5.5.1",
                },
                ("db-id-1",),
            ),
            VolumeSnapshot(
                "807f07622c6d9a7763f29f20dfb73f0b1403a245295b89c831cf0dd2b25ffc84",
                {
                    "com.docker.compose.project": "pdf-http-test",
                    "com.docker.compose.config-hash": "simulated-config-hash",
                },
                ("db-id-1",),
            ),
        ),
    )
    mongo = MongoSnapshot(
        database="pdf_database_test",
        username="pdf_ms3_test",
        auth_database="pdf_database_test",
        configured_host="db",
        configured_port=27017,
        connected=True,
        authenticated_users=(("pdf_ms3_test", "pdf_database_test"),),
        connected_ip="172.31.0.2",
        connected_port=27017,
    )
    return docker, mongo


@pytest.mark.security
def test_accepts_expected_compose_and_mongodb_runtime_identity(tmp_path):
    config = _config(tmp_path)
    docker, mongo = _snapshots(config)

    report = validate_runtime_snapshots(config, docker, mongo)

    assert report.project == "pdf-http-test"
    assert report.services == ("crud-service", "db", "gateway-service")
    assert report.database == "pdf_database_test"
    assert report.mongo_user == "pdf_ms3_test"


@pytest.mark.parametrize(
    "mutation",
    [
        "project",
        "compose_file",
        "working_dir",
        "missing_service",
        "unexpected_service",
        "ambiguous_service",
        "stopped_container",
        "gateway_port",
        "dev_port",
        "mongo_port",
        "ms3_port",
        "network_membership",
        "network_project",
        "db_network_not_internal",
        "wrong_volume",
    ],
)
def test_rejects_invalid_docker_runtime_observations(tmp_path, mutation):
    config = _config(tmp_path)
    docker, mongo = _snapshots(config)
    containers = list(docker.containers)
    networks = list(docker.networks)
    volumes = list(docker.volumes)

    if mutation == "project":
        containers[0] = replace(
            containers[0],
            labels={
                **containers[0].labels,
                "com.docker.compose.project": "pdf-integration",
            },
        )
    elif mutation == "compose_file":
        containers[0] = replace(
            containers[0],
            labels={
                **containers[0].labels,
                "com.docker.compose.project.config_files": "docker-compose.integration.yml",
            },
        )
    elif mutation == "working_dir":
        containers[0] = replace(
            containers[0],
            labels={
                **containers[0].labels,
                "com.docker.compose.project.working_dir": str(tmp_path / "wrong"),
            },
        )
    elif mutation == "missing_service":
        containers.pop()
    elif mutation == "unexpected_service":
        containers.append(
            _container(config, "worker", "worker-id", networks={})
        )
    elif mutation == "ambiguous_service":
        containers.append(
            replace(containers[0], container_id="gateway-id-2")
        )
    elif mutation == "stopped_container":
        containers[1] = replace(containers[1], state="exited")
    elif mutation == "gateway_port":
        containers[0] = replace(
            containers[0],
            ports={
                "8000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "18080"}]
            },
        )
    elif mutation in {"dev_port", "mongo_port", "ms3_port"}:
        index = {"dev_port": 0, "mongo_port": 2, "ms3_port": 1}[mutation]
        service_port = {"dev_port": "8080", "mongo_port": "27018", "ms3_port": "8001"}[
            mutation
        ]
        containers[index] = replace(
            containers[index],
            ports={
                "8000/tcp": [
                    {"HostIp": "127.0.0.1", "HostPort": service_port}
                ]
            },
        )
    elif mutation == "network_membership":
        containers[1] = replace(
            containers[1],
            networks={"pdf-http-test_app_net": containers[1].networks["pdf-http-test_app_net"]},
        )
    elif mutation == "network_project":
        networks[1] = replace(
            networks[1],
            labels={
                **networks[1].labels,
                "com.docker.compose.project": "pdf-integration",
            },
        )
    elif mutation == "db_network_not_internal":
        networks[1] = replace(networks[1], internal=False)
    elif mutation == "wrong_volume":
        volumes[0] = replace(
            volumes[0],
            labels={
                **volumes[0].labels,
                "com.docker.compose.project": "pdf-integration",
            },
        )

    invalid = DockerSnapshot(
        containers=tuple(containers),
        networks=tuple(networks),
        volumes=tuple(volumes),
    )
    with pytest.raises(RuntimeValidationError):
        validate_docker_snapshot(config, invalid)


@pytest.mark.parametrize(
    "mutation",
    [
        "database",
        "username",
        "auth_database",
        "host",
        "disconnected",
        "different_server",
        "wrong_port",
        "wrong_authenticated_user",
    ],
)
def test_rejects_invalid_effective_mongodb_identity(tmp_path, mutation):
    config = _config(tmp_path)
    docker, mongo = _snapshots(config)
    changes = {
        "database": {"database": "pdf_database_dev"},
        "username": {"username": "pdf_ms3_app"},
        "auth_database": {"auth_database": "admin"},
        "host": {"configured_host": "localhost"},
        "disconnected": {"connected": False},
        "different_server": {"connected_ip": "172.31.0.99"},
        "wrong_port": {"connected_port": 27018},
        "wrong_authenticated_user": {
            "authenticated_users": (("pdf_ms3_app", "pdf_database_dev"),)
        },
    }

    with pytest.raises(RuntimeValidationError):
        validate_mongo_snapshot(
            config, docker, replace(mongo, **changes[mutation])
        )


@pytest.mark.security
def test_runtime_failure_diagnostics_never_include_command_output_or_secret():
    secret = "mongodb://pdf_ms3_test:do-not-print@db/pdf_database_test"
    error = RuntimeValidationError(
        "La inspección falló", diagnostic=secret
    )

    assert "do-not-print" not in str(error)
    assert "mongodb://" not in str(error)
    assert secret not in str(error)


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (None, ["docker", "ps"]),
        ("docker", ["docker", "ps"]),
        ("sudo", ["sudo", "-n", "docker", "ps"]),
    ],
)
def test_docker_mode_is_explicit_and_uses_fixed_argument_prefix(
    monkeypatch, mode, expected
):
    if mode is None:
        monkeypatch.delenv("HTTP_TEST_DOCKER_MODE", raising=False)
    else:
        monkeypatch.setenv("HTTP_TEST_DOCKER_MODE", mode)

    assert runtime_validation.docker_command(["docker", "ps"]) == expected


@pytest.mark.parametrize("mode", ["", "sudo docker", "root", "/usr/bin/docker"])
def test_docker_mode_rejects_unapproved_values(monkeypatch, mode):
    monkeypatch.setenv("HTTP_TEST_DOCKER_MODE", mode)

    with pytest.raises(RuntimeValidationError):
        runtime_validation.docker_command(["docker", "ps"])


def test_default_docker_failure_never_falls_back_to_sudo(monkeypatch):
    monkeypatch.delenv("HTTP_TEST_DOCKER_MODE", raising=False)
    observed = []

    def fail(*args, **kwargs):
        observed.append(args[0])
        return subprocess.CompletedProcess(args[0], 1, stdout="", stderr="denied")

    monkeypatch.setattr(subprocess, "run", fail)

    with pytest.raises(RuntimeValidationError):
        run_read_only_command(["docker", "ps"])

    assert observed == [["docker", "ps"]]


def test_explicit_sudo_mode_is_noninteractive_and_keeps_timeout(monkeypatch):
    monkeypatch.setenv("HTTP_TEST_DOCKER_MODE", "sudo")
    observed = {}

    def succeed(arguments, **kwargs):
        observed["arguments"] = arguments
        observed.update(kwargs)
        return subprocess.CompletedProcess(arguments, 0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", succeed)

    assert run_read_only_command(["docker", "ps"], timeout=3) == "ok"
    assert observed["arguments"] == ["sudo", "-n", "docker", "ps"]
    assert observed["timeout"] == 3
    assert observed["shell"] is False


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("docker", ["docker", "inspect", "--format", "{}", "container-id"]),
        (
            "sudo",
            ["sudo", "-n", "docker", "inspect", "--format", "{}", "container-id"],
        ),
    ],
)
def test_docker_command_is_transformed_exactly_once_through_real_runner(
    monkeypatch, mode, expected
):
    monkeypatch.setenv("HTTP_TEST_DOCKER_MODE", mode)
    observed = {}

    def simulated_subprocess(arguments, **kwargs):
        observed["arguments"] = arguments
        observed.update(kwargs)
        return subprocess.CompletedProcess(arguments, 0, stdout="observation", stderr="")

    monkeypatch.setattr(subprocess, "run", simulated_subprocess)

    result = runtime_validation._run_docker(
        run_read_only_command,
        ["docker", "inspect", "--format", "{}", "container-id"],
        2.5,
    )

    assert result == "observation"
    assert observed["arguments"] == expected
    assert observed["arguments"].count("docker") == 1
    assert observed["shell"] is False
    assert observed["timeout"] == 2.5


@pytest.mark.parametrize(
    "mutation",
    [
        "extra_mount",
        "anonymous_shared",
        "anonymous_wrong_name",
        "anonymous_foreign_project",
        "main_labels_null",
    ],
)
def test_mongo_volume_validation_handles_anonymous_configdb_safely(
    tmp_path, mutation
):
    config = _config(tmp_path)
    docker, _ = _snapshots(config)
    db = docker.containers[2]
    volumes = list(docker.volumes)
    mounts = list(db.mounts)
    if mutation == "extra_mount":
        mounts.append(MountSnapshot("bind", "/host/secret", "/unexpected", False))
    elif mutation == "anonymous_shared":
        volumes[1] = replace(
            volumes[1], container_ids=("db-id-1", "other-container")
        )
    elif mutation == "anonymous_wrong_name":
        mounts[1] = replace(mounts[1], name="pdf-http-test_config")
    elif mutation == "anonymous_foreign_project":
        volumes[1] = replace(
            volumes[1],
            labels={"com.docker.compose.project": "pdfinfraestructure"},
        )
    elif mutation == "main_labels_null":
        volumes[0] = replace(volumes[0], labels=None)

    containers = (*docker.containers[:2], replace(db, mounts=tuple(mounts)))
    invalid = replace(docker, containers=containers, volumes=tuple(volumes))
    if mutation == "main_labels_null":
        with pytest.raises(RuntimeValidationError):
            validate_docker_snapshot(config, invalid)
    else:
        with pytest.raises(RuntimeValidationError):
            validate_docker_snapshot(config, invalid)


def test_accepts_anonymous_configdb_with_null_volume_labels(tmp_path):
    config = _config(tmp_path)
    docker, _ = _snapshots(config)
    volumes = list(docker.volumes)
    volumes[1] = replace(volumes[1], labels=None)
    docker = replace(docker, volumes=tuple(volumes))

    validate_docker_snapshot(config, docker)


@pytest.mark.parametrize(
    ("resolved", "accepted"),
    [
        (["172.31.0.2"], True),
        (["172.31.0.99"], False),
        (["172.31.0.2", "172.31.0.3"], False),
        (["172.31.0.2"], False),
    ],
)
def test_mongo_probe_resolves_hostname_and_requires_literal_connected_peer(
    resolved, accepted
):
    observed = runtime_validation.validate_mongo_probe_observations(
        configured_host="db",
        configured_port=27017,
        resolved_addresses=resolved,
        expected_ip="172.31.0.2",
        connected_address=(
            ("db", 27017) if accepted is False and resolved == ["172.31.0.2"] else ("172.31.0.2", 27017)
        ),
        authenticated_users=(("pdf_ms3_test", "pdf_database_test"),),
        database="pdf_database_test",
        username="pdf_ms3_test",
    )
    assert observed is accepted


@pytest.mark.parametrize("gateway_url", ["http://localhost:8001", "http://crud-service:8001"])
def test_rejects_gateway_effective_url_not_test_crud_service(gateway_url):
    with pytest.raises(RuntimeValidationError):
        runtime_validation.validate_gateway_url(gateway_url)


def test_accepts_only_gateway_effective_test_url():
    runtime_validation.validate_gateway_url("http://crud-service:8000")


def test_rejects_network_with_unexpected_container(tmp_path):
    config = _config(tmp_path)
    docker, _ = _snapshots(config)
    app = replace(
        docker.networks[0],
        container_ids=("gateway-id-1", "crud-id-1", "unexpected-id"),
    )
    invalid = replace(docker, networks=(app, docker.networks[1]))

    with pytest.raises(RuntimeValidationError):
        validate_docker_snapshot(config, invalid)


def test_collects_and_validates_complete_runtime_from_simulated_commands(
    tmp_path, monkeypatch
):
    config = _config(tmp_path)
    docker, _ = _snapshots_with_full_ids(config)
    calls = []

    def runner(arguments, timeout):
        calls.append((arguments, timeout))
        command = list(arguments)
        if command[:3] == ["sudo", "-n", "docker"]:
            command = command[2:]
        gateway_id = docker.containers[0].container_id
        crud_id = docker.containers[1].container_id
        if command[:3] == ["docker", "exec", gateway_id]:
            assert command[3:7] == ["uv", "run", "--no-sync", "python"]
            assert "get_settings().MS3_URL" in command[-1]
        if command[:3] == ["docker", "exec", crud_id]:
            assert command[3:7] == ["uv", "run", "--no-sync", "python"]
            assert "from src.config.config import settings" in command[-2]
        return _simulated_command_response(command, docker)

    monkeypatch.delenv("HTTP_TEST_DOCKER_MODE", raising=False)
    report = runtime_validation.validate_runtime_environment(
        config, command_runner=runner
    )

    assert report.mongo_server_matches_test_container
    assert report.database == "pdf_database_test"
    assert len(calls) > 6
    initial_ps = next(args for args, _ in calls if args[:3] == ["docker", "ps", "-aq"])
    assert "--no-trunc" in initial_ps
    volume_queries = [
        args
        for args, _ in calls
        if args[:3] == ["docker", "ps", "-aq"]
        and any(value.startswith("volume=") for value in args)
    ]
    assert volume_queries
    assert all("--no-trunc" in args for args in volume_queries)
    assert all(len(item.container_id) == 64 for item in docker.containers)


def _snapshots_with_full_ids(config):
    docker, mongo = _snapshots(config)
    replacements = {
        "gateway-id-1": "42636e88b4da21cfad7af23ed75613b1fe4ec0d73e53eef0ef47c867ad8dd606",
        "crud-id-1": "a" * 64,
        "db-id-1": "b" * 64,
    }
    containers = tuple(
        replace(item, container_id=replacements[item.container_id])
        for item in docker.containers
    )
    networks = tuple(
        replace(
            item,
            container_ids=tuple(
                replacements.get(value, value) for value in item.container_ids
            ),
        )
        for item in docker.networks
    )
    volumes = tuple(
        replace(
            item,
            container_ids=tuple(
                replacements.get(value, value) for value in item.container_ids
            ),
        )
        for item in docker.volumes
    )
    return replace(
        docker,
        containers=containers,
        networks=networks,
        volumes=volumes,
    ), mongo


def _simulated_command_response(arguments, docker):
    if arguments[:3] == ["docker", "ps", "-aq"] and "--filter" in arguments:
        filter_value = arguments[arguments.index("--filter") + 1]
        if filter_value.startswith("label="):
            ids = [item.container_id for item in docker.containers]
            if "--no-trunc" not in arguments:
                ids = [value[:12] for value in ids]
            return "\n".join(ids)
        volume = filter_value.removeprefix("volume=")
        ids = [
            container_id
            for item in docker.volumes
            if item.name == volume
            for container_id in item.container_ids
        ]
        if "--no-trunc" not in arguments:
            ids = [value[:12] for value in ids]
        return "\n".join(ids)
    if arguments[:3] == ["docker", "inspect", "--format"]:
        container = next(
            item
            for item in docker.containers
            if item.container_id == arguments[-1]
            or item.container_id.startswith(arguments[-1])
        )
        mounts = [
            {
                "Type": item.mount_type,
                "Name": item.name or None,
                "Destination": item.destination,
                "RW": item.read_write,
                "Source": item.source,
            }
            for item in container.mounts
        ]
        return "\n".join(
            (
                json.dumps(container.labels),
                json.dumps(container.ports),
                json.dumps(
                    {
                        name: {
                            "Aliases": attachment.aliases,
                            "IPAddress": attachment.ip_address,
                        }
                        for name, attachment in container.networks.items()
                    }
                ),
                container.state,
                json.dumps(mounts),
                container.hostname,
            )
        )
    if arguments[:3] == ["docker", "network", "inspect"]:
        network = next(item for item in docker.networks if item.name == arguments[-1])
        return "\n".join(
            (
                json.dumps(network.labels),
                str(network.internal).lower(),
                json.dumps({item: {} for item in network.container_ids}),
            )
        )
    if arguments[:3] == ["docker", "volume", "inspect"]:
        volume = next(item for item in docker.volumes if item.name == arguments[-1])
        return json.dumps(volume.labels)
    if arguments[:2] == ["docker", "exec"]:
        container = next(
            item for item in docker.containers if item.container_id == arguments[2]
        )
        service = container.labels["com.docker.compose.service"]
        if service == "gateway-service":
            return "http://crud-service:8000\n"
        if service == "crud-service":
            return json.dumps(
            {
                "ok": True,
                "database": "pdf_database_test",
                "username": "pdf_ms3_test",
                "auth_database": "pdf_database_test",
                "configured_host": "db",
                "configured_port": 27017,
                "connected": True,
                "authenticated_users": [["pdf_ms3_test", "pdf_database_test"]],
                "connected_ip": "172.31.0.2",
                "connected_port": 27017,
            }
            )
    raise AssertionError("unexpected simulated command")


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (
            subprocess.TimeoutExpired(["docker"], 8, stderr="password=hidden"),
            "agotó su timeout",
        ),
        (
            OSError("mongodb://user:secret@db"),
            "No se pudo ejecutar",
        ),
    ],
)
def test_external_command_failures_have_safe_diagnostics(
    monkeypatch, failure, message
):
    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(subprocess, "run", fail)

    with pytest.raises(RuntimeValidationError) as caught:
        run_read_only_command(["docker", "inspect"], timeout=1)

    assert message in str(caught.value)
    assert "secret" not in str(caught.value)
    assert "password" not in str(caught.value)


def test_nonzero_inspection_exit_does_not_expose_stderr(monkeypatch):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 1, stdout="", stderr="mongodb://user:secret@db"
        ),
    )

    with pytest.raises(RuntimeValidationError) as caught:
        run_read_only_command(["docker", "inspect"])

    assert "terminó con error" in str(caught.value)
    assert "secret" not in str(caught.value)


def test_inspection_runner_receives_argument_vector_and_explicit_timeout(
    tmp_path,
):
    config = _config(tmp_path)

    def fail_first_command(arguments, timeout):
        assert arguments[:3] == ["docker", "ps", "-aq"]
        assert "--no-trunc" in arguments
        assert timeout > 0
        raise RuntimeValidationError("safe simulated inspection failure")

    with pytest.raises(RuntimeValidationError, match="safe simulated"):
        collect_docker_snapshot(config, command_runner=fail_first_command)
