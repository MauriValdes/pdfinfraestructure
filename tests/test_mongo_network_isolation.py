import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.mongo_network_isolation import (
    AmbiguousDockerOperation,
    DockerCommandRunner,
    Evidence,
    IsolationError,
    IsolationTarget,
    MongoNetworkIsolationAdapter,
    _Snapshot,
)


class FakeRunner:
    def __init__(self, response=""):
        self.response = response
        self.commands = []

    async def run(self, argv, *, timeout, mutating=False):
        self.commands.append((tuple(argv), timeout, mutating))
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


def make_target(tmp_path: Path) -> IsolationTarget:
    compose = tmp_path / "compose.yml"
    compose.write_text("services: {}\n", encoding="utf-8")
    return IsolationTarget(
        project="fixture-unique",
        project_directory=tmp_path,
        compose_file=compose,
        mongo_service="mongo",
        mongo_volume="mongo_data",
        writer_network="writers",
        controller_network="control",
        offline_network="offline",
        external_network="external",
        writer_services=("writer", "restart_probe"),
        writer_network_allowlist={
            "writer": ("writers",),
            "restart_probe": ("writers",),
        },
        external_services=("external_probe",),
        controller_service="controller",
        offline_service="offline_client",
        persistent_probe_services=("writer", "restart_probe"),
        compose_profiles=("controller", "offline"),
        operation_timeout_seconds=3,
    )


def make_snapshot(target: IsolationTarget) -> _Snapshot:
    service_names = (
        target.mongo_service,
        *target.writer_services,
        *target.external_services,
        target.controller_service,
        target.offline_service,
    )
    ids = {name: f"{index:064x}" for index, name in enumerate(service_names, 1)}
    networks_for = {
        target.mongo_service: (target.writer_network, target.controller_network),
        **{
            name: target.writer_network_allowlist[name]
            for name in target.writer_services
        },
        **{name: (target.external_network,) for name in target.external_services},
        target.controller_service: (target.controller_network,),
        target.offline_service: (target.offline_network,),
    }
    containers = {}
    for name in service_names:
        logical_networks = networks_for[name]
        containers[name] = {
            "Id": ids[name],
            "Config": {
                "Labels": {
                    "com.docker.compose.project": target.project,
                    "com.docker.compose.service": name,
                },
            },
            "State": {"Status": "created" if name == target.offline_service else "running"},
            "HostConfig": {
                "Privileged": False,
                "NetworkMode": f"{target.project}_{logical_networks[0]}",
                "RestartPolicy": {"Name": "no"},
                "Links": None,
            },
            "NetworkSettings": {
                "Ports": {"27017/tcp": None} if name == target.mongo_service else {},
                "Networks": {
                    f"{target.project}_{network}": {
                        "IPAddress": f"172.29.{position}.{10 + list(networks_for).index(name)}"
                    }
                    for position, network in enumerate(logical_networks, 1)
                },
            },
            "Mounts": (
                [
                    {
                        "Type": "volume",
                        "Name": f"{target.project}_{target.mongo_volume}",
                        "Destination": "/data/db",
                        "RW": True,
                    },
                    {
                        "Type": "bind",
                        "Name": "",
                        "Destination": "/docker-entrypoint-initdb.d/10-users.js",
                        "RW": False,
                    },
                ]
                if name == target.mongo_service
                else []
            ),
        }
    network_members = {
        target.writer_network: {ids[target.mongo_service], *(ids[name] for name in target.writer_services)},
        target.controller_network: {ids[target.mongo_service], ids[target.controller_service]},
        target.offline_network: (
            {ids[target.offline_service]}
            if containers[target.offline_service]["State"]["Status"] == "running"
            else set()
        ),
        target.external_network: {ids[name] for name in target.external_services},
    }
    for network_name in {
        network
        for networks in target.writer_network_allowlist.values()
        for network in networks
    } - set(network_members):
        network_members[network_name] = {
            ids[service]
            for service in target.writer_services
            if network_name in target.writer_network_allowlist[service]
        }
    networks = {
        name: {
            "Id": f"{index:064x}",
            "Name": f"{target.project}_{name}",
            "Labels": {"com.docker.compose.project": target.project},
            "Internal": name in {target.offline_network, target.external_network},
            "Containers": {container_id: {} for container_id in members},
        }
        for index, (name, members) in enumerate(network_members.items(), 1)
    }
    return _Snapshot(
        containers=containers,
        networks=networks,
        mongo_ips={
            target.writer_network: "172.29.1.10",
            target.controller_network: "172.29.2.10",
        },
        volume={
            "Name": f"{target.project}_{target.mongo_volume}",
            "Driver": "local",
            "Scope": "local",
            "Labels": {
                "com.docker.compose.project": target.project,
                "com.docker.compose.volume": target.mongo_volume,
            },
        },
    )


def make_offline_snapshot(target: IsolationTarget, *, stop_writers=False) -> _Snapshot:
    snapshot = make_snapshot(target)
    mongo = snapshot.containers[target.mongo_service]
    mongo_networks = mongo["NetworkSettings"]["Networks"]
    mongo_networks.pop(f"{target.project}_{target.writer_network}")
    mongo_networks.pop(f"{target.project}_{target.controller_network}")
    mongo_networks[f"{target.project}_{target.offline_network}"] = {
        "IPAddress": "172.29.3.10"
    }
    snapshot.networks[target.writer_network]["Containers"].pop(mongo["Id"])
    snapshot.networks[target.controller_network]["Containers"].pop(mongo["Id"])
    snapshot.networks[target.offline_network]["Containers"][mongo["Id"]] = {}
    offline = snapshot.containers[target.offline_service]
    offline["State"]["Status"] = "running"
    offline["NetworkSettings"]["Networks"][f"{target.project}_{target.offline_network}"] = {
        "IPAddress": "172.29.3.11"
    }
    snapshot.networks[target.offline_network]["Containers"][offline["Id"]] = {}
    snapshot.mongo_ips.clear()
    snapshot.mongo_ips.update({
        target.offline_network: "172.29.3.10",
        target.writer_network: "172.29.1.10",
        target.controller_network: "172.29.2.10",
    })
    if stop_writers:
        for service in target.writer_services:
            container = snapshot.containers[service]
            container["State"].update(Status="exited", Running=False)
            for network in target.writer_network_allowlist[service]:
                snapshot.networks[network]["Containers"].pop(container["Id"], None)
    return snapshot


def test_target_requires_explicit_disjoint_inventories_and_session_probes(tmp_path):
    target = make_target(tmp_path)
    assert target.persistent_probe_services == target.writer_services
    with pytest.raises(ValueError, match="established-session"):
        IsolationTarget(
            **{
                **target.__dict__,
                "persistent_probe_services": ("writer",),
            }
        )
    with pytest.raises(ValueError, match="disjoint"):
        IsolationTarget(
            **{
                **target.__dict__,
                "external_services": ("writer",),
            }
        )


def test_quarantine_allowlist_accepts_stopped_inventoried_writers(tmp_path):
    target = make_target(tmp_path)
    snapshot = make_snapshot(target)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot.containers[target.mongo_service]["NetworkSettings"]["Networks"].pop(
        f"{target.project}_{target.writer_network}"
    )
    snapshot.containers[target.mongo_service]["NetworkSettings"]["Networks"][
        f"{target.project}_{target.controller_network}"
    ] = {"IPAddress": "172.29.2.10"}
    snapshot.networks[target.writer_network]["Containers"].pop(
        snapshot.containers[target.mongo_service]["Id"]
    )
    for service in target.writer_services:
        snapshot.containers[service]["State"]["Status"] = "exited"
        snapshot.containers[service]["State"]["Running"] = False
        snapshot.networks[target.writer_network]["Containers"].pop(
            snapshot.containers[service]["Id"]
        )
    adapter._validate_snapshot(snapshot, "quarantine")
    snapshot.networks[target.writer_network]["Containers"]["unknown-writer-id"] = {}
    with pytest.raises(IsolationError, match="unexpected or missing member"):
        adapter._validate_snapshot(snapshot, "quarantine")


def test_quarantine_does_not_allow_uninventoried_writer_network_route(tmp_path):
    target = make_target(tmp_path)
    snapshot = make_snapshot(target)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot.containers[target.writer_services[0]]["NetworkSettings"]["Networks"][
        f"{target.project}_{target.controller_network}"
    ] = {"IPAddress": "172.29.2.99"}
    with pytest.raises(IsolationError, match="unexpected network route"):
        adapter._validate_snapshot(snapshot, "initial")


def test_offline_denial_probes_skip_stopped_writers(tmp_path, monkeypatch):
    target = make_target(tmp_path)
    snapshot = make_offline_snapshot(target, stop_writers=True)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    adapter._stage = "offline"
    called = []

    async def probe(service, operation, label, **kwargs):
        called.append(service)
        return {"ok": False}

    monkeypatch.setattr(adapter, "_require_probe", probe)
    asyncio.run(
        adapter._run_denial_probes(
            snapshot,
            sources=(*target.writer_services, *target.external_services),
            hosts=("172.29.3.10",),
            phase="offline",
        )
    )
    assert not set(target.writer_services).intersection(called)
    assert target.external_services[0] in called


def test_recover_mongo_rejects_active_writer_before_mutation(tmp_path, monkeypatch):
    target = make_target(tmp_path)
    runner = FakeRunner()
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)
    snapshot = make_offline_snapshot(target)
    adapter._stage = "offline"

    async def snapshot_now():
        return snapshot

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)
    with pytest.raises(IsolationError, match="every writer stopped"):
        asyncio.run(adapter.recover_mongo())
    assert runner.commands == []


def _exercise_recover_mongo_probe_sequence(
    monkeypatch, tmp_path, probe_outcomes, *, timeout=1.0
):
    import scripts.mongo_network_isolation as isolation_module

    target = replace(make_target(tmp_path), operation_timeout_seconds=timeout)
    runner = FakeRunner()
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)
    adapter._stage = "offline"
    snapshot = make_offline_snapshot(target, stop_writers=True)
    adapter._resource_ids = {
        service: container["Id"] for service, container in snapshot.containers.items()
    }
    adapter._network_ids = {
        name: network["Id"] for name, network in snapshot.networks.items()
    }
    adapter._volume_identity = adapter._volume_fingerprint(snapshot.volume)
    adapter._mongo_mount_identity = adapter._mongo_mount_fingerprint(snapshot)
    monkeypatch.setattr(adapter, "_snapshot", lambda: _async_value(snapshot))
    monkeypatch.setattr(
        adapter,
        "_inspect_container_id",
        lambda _container_id: _async_value({"State": {"Status": "exited"}}),
    )

    outcomes = iter(probe_outcomes)
    probe_calls = []

    async def probe(*_args, **_kwargs):
        probe_calls.append(True)
        outcome = next(outcomes)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(adapter, "_require_probe", probe)
    clock = [0.0]

    async def advance_sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(isolation_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(isolation_module.asyncio, "sleep", advance_sleep)
    return adapter, probe_calls


async def _async_value(value):
    return value


def test_recover_mongo_retries_failed_offline_probes_until_connected(
    tmp_path, monkeypatch
):
    from scripts.mongo_network_isolation import ProbeFailure

    adapter, probe_calls = _exercise_recover_mongo_probe_sequence(
        monkeypatch,
        tmp_path,
        [
            ProbeFailure("connectivity", error_type="ServerSelectionTimeoutError"),
            ProbeFailure("connectivity", error_type="ConnectionFailure"),
            {"ok": True, "kind": "connected"},
        ],
    )

    result = asyncio.run(adapter.recover_mongo())

    assert result.operation == "recover_mongo"
    assert result.verified is True
    assert len(probe_calls) == 3


@pytest.mark.parametrize(
    ("category", "error_type"),
    [
        ("connectivity", "ServerSelectionTimeoutError"),
        ("authentication", "AuthenticationFailure"),
        ("invalid_response", None),
        ("execution", "DockerCommandError"),
    ],
)
def test_recover_mongo_deadline_preserves_last_sanitized_probe_category(
    tmp_path, monkeypatch, caplog, category, error_type
):
    from scripts.mongo_network_isolation import ProbeFailure

    last_failure = ProbeFailure(category, error_type=error_type)
    adapter, probe_calls = _exercise_recover_mongo_probe_sequence(
        monkeypatch,
        tmp_path,
        [
            ProbeFailure("connectivity", error_type="ServerSelectionTimeoutError"),
            last_failure,
        ],
        timeout=0.5,
    )

    with pytest.raises(IsolationError) as raised:
        asyncio.run(adapter.recover_mongo())

    message = str(raised.value)
    assert f"last_probe_category={category}" in message
    assert f"last_probe_category={category}" in caplog.text
    if error_type:
        assert f"last_probe_error_type={error_type}" in message
        assert f"last_probe_error_type={error_type}" in caplog.text
    else:
        assert "last_probe_error_type=" not in message
    assert len(probe_calls) == 2


@pytest.mark.parametrize(
    ("response", "category"),
    [
        (
            '{"ok":false,"kind":"connectivity_denied",'
            '"error":"ServerSelectionTimeoutError"}',
            "connectivity",
        ),
        (
            '{"ok":false,"kind":"unexpected_mongo_error",'
            '"error":"AuthenticationFailure","detail":"password=private"}',
            "authentication",
        ),
        ("not-json-with-private-credential", "invalid_response"),
    ],
)
def test_offline_probe_failures_have_sanitized_categories(
    tmp_path, response, category
):
    runner = FakeRunner(response)
    runner.env = {"MONGO_URI": "mongodb://backup:private@mongo:27017/lab"}
    adapter = MongoNetworkIsolationAdapter(
        make_target(tmp_path), runner=runner
    )
    adapter._resource_ids[adapter.target.offline_service] = "a" * 64

    with pytest.raises(IsolationError) as raised:
        asyncio.run(
            adapter._require_probe(
                adapter.target.offline_service,
                "ping",
                "probe-category",
                expected="connected",
            )
        )

    assert raised.value.category == category
    assert "private" not in str(raised.value)


def test_offline_probe_execution_failure_is_categorized_without_error_text(tmp_path):
    from scripts.mongo_network_isolation import DockerCommandError

    uri = "mongodb://backup:private-password@mongo:27017/lab"
    runner = FakeRunner(DockerCommandError(f"failed to run {uri}"))
    runner.env = {"MONGO_URI": uri}
    adapter = MongoNetworkIsolationAdapter(make_target(tmp_path), runner=runner)
    adapter._resource_ids[adapter.target.offline_service] = "a" * 64

    with pytest.raises(IsolationError) as raised:
        asyncio.run(
            adapter._require_probe(
                adapter.target.offline_service,
                "ping",
                "probe-execution",
                expected="connected",
            )
        )

    assert raised.value.category == "execution"
    assert raised.value.error_type == "DockerCommandError"
    assert uri not in str(raised.value)
    assert "private-password" not in str(raised.value)


def test_restore_initial_topology_requires_explicit_successful_cycle_gate(
    tmp_path, monkeypatch
):
    target = make_target(tmp_path)
    runner = FakeRunner()
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)
    snapshot = make_offline_snapshot(target, stop_writers=True)

    async def snapshot_now():
        return snapshot

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)
    with pytest.raises(IsolationError, match="confirmation required"):
        asyncio.run(adapter.restore_initial_topology(operator_confirmation=""))
    assert runner.commands == []


def test_restore_initial_topology_requires_stopped_writers_before_mutation(
    tmp_path, monkeypatch
):
    target = make_target(tmp_path)
    runner = FakeRunner()
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)
    snapshot = make_offline_snapshot(target, stop_writers=False)

    async def snapshot_now():
        return snapshot

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)
    with pytest.raises(IsolationError, match="every writer stopped"):
        asyncio.run(
            adapter.restore_initial_topology(
                operator_confirmation=(
                    "I_VERIFIED_A2_COMPLETED_WITH_CLOSED_WINDOW_AND_CLEAN_JOURNAL"
                )
            )
        )
    assert runner.commands == []


def test_restore_initial_topology_reuses_resources_and_verifies_connectivity(
    tmp_path, monkeypatch
):
    target = make_target(tmp_path)
    runner = FakeRunner()
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)
    before = make_offline_snapshot(target, stop_writers=True)
    after = make_snapshot(target)
    for service in target.writer_services:
        after.containers[service]["HostConfig"]["RestartPolicy"]["Name"] = (
            "unless-stopped"
        )
    snapshots = iter((before, after))

    async def next_snapshot():
        return next(snapshots)

    probes = []

    async def connected(service, operation, label, **kwargs):
        probes.append((service, operation))
        return {"ok": True}

    monkeypatch.setattr(adapter, "_snapshot", next_snapshot)
    monkeypatch.setattr(adapter, "_require_probe", connected)
    evidence = asyncio.run(
        adapter.restore_initial_topology(
            operator_confirmation=(
                "I_VERIFIED_A2_COMPLETED_WITH_CLOSED_WINDOW_AND_CLEAN_JOURNAL"
            )
        )
    )

    assert evidence.verified is True
    assert evidence.simulated is False
    assert evidence.details["same_volume"] is True
    assert adapter._stage == "initial"
    assert len(runner.commands) == 7
    assert all(mutating for _argv, _timeout, mutating in runner.commands)
    assert [service for service, _operation in probes] == [
        target.controller_service,
        *target.writer_services,
    ]


def _interrupted_recovery_fixture(tmp_path):
    target = replace(
        make_target(tmp_path),
        mongo_auxiliary_volume_mounts=("/data/configdb",),
    )
    before = make_offline_snapshot(target, stop_writers=True)
    mongo = before.containers[target.mongo_service]
    mongo["State"]["Health"] = {"Status": "healthy"}
    mongo["Mounts"].append(
        {
            "Type": "volume",
            "Name": "configdb-volume",
            "Destination": "/data/configdb",
            "RW": True,
        }
    )
    expected = {
        "mongo_container_id": mongo["Id"],
        "writer_container_ids": {
            service: before.containers[service]["Id"]
            for service in target.writer_services
        },
        "network_ids": {
            name: before.networks[name]["Id"]
            for name in (
                target.writer_network,
                target.controller_network,
                target.offline_network,
                target.external_network,
            )
        },
        "mongo_data_volume": f"{target.project}_{target.mongo_volume}",
        "mongo_configdb_volume": "configdb-volume",
        "writer_restart_policies": {
            service: "unless-stopped" for service in target.writer_services
        },
    }
    return target, before, expected


def test_interrupted_topology_inspection_is_read_only_and_identity_pinned(
    tmp_path, monkeypatch
):
    target, before, expected = _interrupted_recovery_fixture(tmp_path)
    runner = FakeRunner()
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)

    async def snapshot_now():
        return before

    probes = []

    async def connected(service, operation, label, **kwargs):
        probes.append((service, operation, kwargs))
        return {"ok": True, "kind": "connected"}

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)
    monkeypatch.setattr(adapter, "_require_probe", connected)

    evidence = asyncio.run(adapter.inspect_interrupted_topology(expected=expected))

    assert evidence.operation == "inspect_interrupted_topology"
    assert evidence.verified is True and evidence.simulated is False
    assert evidence.details["mongo_networks"] == ["offline"]
    assert evidence.details["mongo_health"] == "healthy"
    assert evidence.details["offline_ping"] == "not_probed"
    assert probes == []
    assert runner.commands == []
    assert adapter._stage is None

    bad_expected = {**expected, "mongo_container_id": "another-container"}
    probes.clear()
    with pytest.raises(IsolationError, match="MongoDB container identity changed"):
        asyncio.run(adapter.inspect_interrupted_topology(expected=bad_expected))
    assert probes == []
    assert runner.commands == []


def test_interrupted_topology_restore_requires_recovery_gate_and_verifies_all_routes(
    tmp_path, monkeypatch
):
    target, before, expected = _interrupted_recovery_fixture(tmp_path)
    runner = FakeRunner()
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)
    after = make_snapshot(target)
    after.containers[target.mongo_service]["State"]["Health"] = {"Status": "healthy"}
    after.containers[target.mongo_service]["Mounts"].append(
        {
            "Type": "volume",
            "Name": "configdb-volume",
            "Destination": "/data/configdb",
            "RW": True,
        }
    )
    for service in target.writer_services:
        after.containers[service]["HostConfig"]["RestartPolicy"]["Name"] = (
            "unless-stopped"
        )
    snapshots = iter((before, before, after))

    async def next_snapshot():
        return next(snapshots)

    probes = []

    async def connected(service, operation, label, **kwargs):
        probes.append((service, operation))
        return {"ok": True, "kind": "connected"}

    monkeypatch.setattr(adapter, "_snapshot", next_snapshot)
    monkeypatch.setattr(adapter, "_require_probe", connected)
    with pytest.raises(IsolationError, match="interrupted-run recovery confirmation"):
        asyncio.run(
            adapter.restore_interrupted_topology(
                operator_confirmation="",
                expected=expected,
            )
        )
    assert runner.commands == []

    evidence = asyncio.run(
        adapter.restore_interrupted_topology(
            operator_confirmation=adapter.INTERRUPTED_RECOVERY_CONFIRMATION,
            expected=expected,
        )
    )

    assert evidence.operation == "restore_interrupted_topology"
    assert evidence.verified is True and evidence.simulated is False
    assert evidence.details["initial_topology_verified"] is True
    assert evidence.details["same_resources"] is True
    assert evidence.details["same_volume"] is True
    assert evidence.details["mongo_networks"] == ["control", "writers"]
    assert evidence.details["pings"] == {
        target.controller_service: "connected",
        **{service: "connected" for service in target.writer_services},
    }
    assert len(runner.commands) == 7
    assert all(mutating for _argv, _timeout, mutating in runner.commands)
    assert [service for service, _operation in probes] == [
        target.controller_service,
        *target.writer_services,
    ]


def test_offline_probe_uri_reaches_exec_environment_not_argv_or_logs(
    tmp_path, monkeypatch, caplog
):
    import scripts.mongo_network_isolation as isolation_module

    target = make_target(tmp_path)
    backup_uri = "mongodb://backup:secret-value@mongo:27017/lab?authSource=lab"
    captured = {}

    class Process:
        returncode = 0

        async def communicate(self):
            return b'{"ok":true,"kind":"connected"}', b""

    async def create_subprocess_exec(*argv, **kwargs):
        captured["argv"] = argv
        captured["env"] = kwargs["env"]
        return Process()

    monkeypatch.setattr(
        isolation_module.asyncio,
        "create_subprocess_exec",
        create_subprocess_exec,
    )
    runner = DockerCommandRunner(env={"MONGO_URI": backup_uri})
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)
    adapter._resource_ids[target.offline_service] = "a" * 64

    result = asyncio.run(
        adapter._require_probe(
            target.offline_service,
            "ping",
            "offline-readiness",
            expected="connected",
        )
    )

    assert result == {"ok": True, "kind": "connected", "error": None}
    argv = captured["argv"]
    assert tuple(argv) == (
        "docker",
        "exec",
        "--env",
        "MONGO_URI",
        "a" * 64,
        "python",
        "/lab/probe.py",
        "once",
        "ping",
        "offline-readiness",
    )
    assert backup_uri not in argv
    assert "secret-value" not in argv
    assert captured["env"]["MONGO_URI"] == backup_uri
    assert backup_uri not in caplog.text
    assert "secret-value" not in caplog.text


def test_docker_runner_redacts_uri_and_password_from_execution_errors(
    monkeypatch, caplog
):
    import scripts.mongo_network_isolation as isolation_module
    from scripts.mongo_network_isolation import DockerCommandError

    uri = "mongodb://backup:secret-value@mongo:27017/lab?authSource=lab"
    raw_password = "secret-value"

    class Process:
        returncode = 1

        async def communicate(self):
            return b"", f"failed for {uri}; password={raw_password}".encode()

    async def create_subprocess_exec(*_argv, **_kwargs):
        return Process()

    monkeypatch.setattr(
        isolation_module.asyncio,
        "create_subprocess_exec",
        create_subprocess_exec,
    )
    runner = DockerCommandRunner(env={"MONGO_URI": uri})

    with pytest.raises(DockerCommandError) as raised:
        asyncio.run(
            runner.run(
                ("docker", "compose", "exec", "-T", "--env", "MONGO_URI"),
                timeout=1,
            )
        )

    assert uri not in str(raised.value)
    assert raw_password not in str(raised.value)
    assert uri not in caplog.text
    assert raw_password not in caplog.text


def test_docker_runner_persists_private_sanitized_exit_evidence(
    tmp_path, monkeypatch
):
    import scripts.mongo_network_isolation as isolation_module
    from scripts.mongo_network_isolation import DockerCommandError

    uri = "mongodb://inspector:private-pass@mongo:27017/admin?authSource=admin"
    evidence_path = tmp_path / "private" / "docker-command-error.json"

    class Process:
        returncode = 125

        async def communicate(self):
            return b"", f"denied for {uri}; password=private-pass".encode()

    async def create_subprocess_exec(*_argv, **_kwargs):
        return Process()

    monkeypatch.setattr(
        isolation_module.asyncio,
        "create_subprocess_exec",
        create_subprocess_exec,
    )
    runner = DockerCommandRunner(
        env={"STAGE6_INSPECTOR_URI": uri},
        error_evidence_path=evidence_path,
    )

    with pytest.raises(DockerCommandError) as raised:
        asyncio.run(runner.run(("docker", "exec", "--env", "MONGO_URI"), timeout=1))

    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["exit_code"] == 125
    assert evidence["stderr"] == (
        "denied for [MONGODB_URI_REDACTED] password=[SECRET_REDACTED]"
    )
    assert raised.value.exit_code == 125
    assert raised.value.sanitized_stderr == evidence["stderr"]
    assert evidence_path.stat().st_mode & 0o777 == 0o600
    assert uri not in evidence_path.read_text(encoding="utf-8")
    assert "private-pass" not in str(raised.value)


def test_preconditions_match_controller_pre_and_post_drain_phase(tmp_path, monkeypatch):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot = make_snapshot(target)

    async def snapshot_now():
        return snapshot

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)
    before = asyncio.run(
        adapter.validate_preconditions(phase="network_quarantined")
    )
    assert before.details["preconditions_valid"] is True

    snapshot = make_offline_snapshot(target, stop_writers=True)
    adapter._mongo_ips.update(snapshot.mongo_ips)
    after = asyncio.run(adapter.validate_preconditions(phase="writers_drained"))
    assert after.details["preconditions_valid"] is True


def test_window_validation_pins_container_network_volume_and_live_ips(tmp_path, monkeypatch):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot = make_offline_snapshot(target, stop_writers=True)
    adapter._stage = "offline"
    adapter._resource_ids = {
        service: container["Id"] for service, container in snapshot.containers.items()
    }
    adapter._network_ids = {
        name: network["Id"] for name, network in snapshot.networks.items()
    }
    adapter._volume_identity = adapter._volume_fingerprint(snapshot.volume)
    adapter._mongo_mount_identity = adapter._mongo_mount_fingerprint(snapshot)
    adapter._mongo_ips.update(snapshot.mongo_ips)
    adapter._window_identity = adapter._window_fingerprint(snapshot)

    async def snapshot_now():
        return snapshot

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)
    evidence = asyncio.run(adapter.validate_window(operation="open"))
    assert evidence.details["window_valid"] is True
    assert evidence.details["mongo_ip_current"] is True

    snapshot.mongo_ips[target.offline_network] = "172.29.3.99"
    snapshot.containers[target.mongo_service]["NetworkSettings"]["Networks"][
        f"{target.project}_{target.offline_network}"
    ]["IPAddress"] = "172.29.3.99"
    with pytest.raises(IsolationError, match="topology changed|IP changed"):
        asyncio.run(adapter.validate_window(operation="assert_active"))


def _prepare_verified_offline_adapter(adapter, snapshot):
    adapter._stage = "offline"
    adapter._resource_ids = {
        service: container["Id"] for service, container in snapshot.containers.items()
    }
    adapter._network_ids = {
        name: network["Id"] for name, network in snapshot.networks.items()
    }
    adapter._volume_identity = adapter._volume_fingerprint(snapshot.volume)
    adapter._mongo_mount_identity = adapter._mongo_mount_fingerprint(snapshot)
    adapter._mongo_ips.update(snapshot.mongo_ips)
    adapter._window_identity = adapter._window_fingerprint(snapshot)


def test_offline_probe_evidence_publishes_the_fully_bound_mongo_endpoint(
    tmp_path, monkeypatch
):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot = make_offline_snapshot(target, stop_writers=True)
    _prepare_verified_offline_adapter(adapter, snapshot)

    async def snapshot_now():
        return snapshot

    async def connected_probe(*_args, **_kwargs):
        return {"ok": True, "kind": "connected", "error": None}

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)
    monkeypatch.setattr(adapter, "_require_probe", connected_probe)

    evidence = asyncio.run(adapter.probe_offline_allowed())

    assert evidence.details["mongo_endpoint"] == {
        "host": "172.29.3.10",
        "port": 27017,
        "container_id": snapshot.containers[target.mongo_service]["Id"],
        "project": target.project,
        "network": target.offline_network,
        "network_name": f"{target.project}_{target.offline_network}",
        "network_id": snapshot.networks[target.offline_network]["Id"],
        "volume": f"{target.project}_{target.mongo_volume}",
        "volume_driver": snapshot.volume["Driver"],
        "volume_scope": snapshot.volume["Scope"],
    }
    assert evidence.details["mongo_ip"] == evidence.details["mongo_endpoint"]["host"]


def test_window_validation_returns_current_endpoint_identity(tmp_path, monkeypatch):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot = make_offline_snapshot(target, stop_writers=True)
    _prepare_verified_offline_adapter(adapter, snapshot)

    async def snapshot_now():
        return snapshot

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)

    evidence = asyncio.run(adapter.validate_window(operation="assert_active"))

    assert evidence.details["mongo_endpoint"]["host"] == "172.29.3.10"
    assert evidence.details["mongo_endpoint"]["port"] == 27017
    assert evidence.details["mongo_endpoint"]["container_id"] == snapshot.containers["mongo"]["Id"]
    assert evidence.details["mongo_endpoint"]["project"] == target.project
    assert evidence.details["mongo_endpoint"]["network"] == target.offline_network
    assert evidence.details["mongo_endpoint"]["volume"] == f"{target.project}_{target.mongo_volume}"


def test_endpoint_evidence_rejects_missing_or_unexpected_mongo_port(
    tmp_path, monkeypatch
):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot = make_offline_snapshot(target, stop_writers=True)
    _prepare_verified_offline_adapter(adapter, snapshot)
    ports = snapshot.containers[target.mongo_service]["NetworkSettings"]["Ports"]
    del ports["27017/tcp"]
    ports["27018/tcp"] = None

    async def snapshot_now():
        return snapshot

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)

    with pytest.raises(IsolationError, match="27017/tcp|MongoDB endpoint"):
        asyncio.run(adapter.validate_window(operation="assert_active"))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("container_identity", "container identity changed|unexpected or missing member"),
        ("network_identity", "network identity changed"),
        ("volume_identity", "volume identity changed"),
        ("alternate_mongo_route", "MongoDB network allowlist mismatch"),
    ],
)
def test_window_endpoint_evidence_rejects_identity_volume_and_topology_changes(
    tmp_path, monkeypatch, change, message
):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot = make_offline_snapshot(target, stop_writers=True)
    _prepare_verified_offline_adapter(adapter, snapshot)
    if change == "container_identity":
        snapshot.containers[target.mongo_service]["Id"] = "f" * 64
    elif change == "network_identity":
        snapshot.networks[target.offline_network]["Id"] = "e" * 64
    elif change == "volume_identity":
        snapshot.volume["Name"] = "other_project_mongo_data"
    elif change == "alternate_mongo_route":
        snapshot.containers[target.mongo_service]["NetworkSettings"]["Networks"][
            f"{target.project}_external"
        ] = {"IPAddress": "172.29.8.10"}

    async def snapshot_now():
        return snapshot

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)

    with pytest.raises(IsolationError, match=message):
        asyncio.run(adapter.validate_window(operation="assert_active"))


def test_offline_probe_never_returns_endpoint_evidence_when_connectivity_fails(
    tmp_path, monkeypatch
):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot = make_offline_snapshot(target, stop_writers=True)
    _prepare_verified_offline_adapter(adapter, snapshot)

    async def snapshot_now():
        return snapshot

    async def failed_probe(*_args, **_kwargs):
        raise IsolationError("offline Mongo positive connectivity probe failed")

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)
    monkeypatch.setattr(adapter, "_require_probe", failed_probe)

    with pytest.raises(IsolationError, match="positive connectivity probe failed"):
        asyncio.run(adapter.probe_offline_allowed())


def test_offline_probe_revalidates_identity_after_connectivity_checks(
    tmp_path, monkeypatch
):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot = make_offline_snapshot(target, stop_writers=True)
    _prepare_verified_offline_adapter(adapter, snapshot)
    calls = 0

    async def snapshot_now():
        return snapshot

    async def connected_probe(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            snapshot.containers[target.mongo_service]["NetworkSettings"]["Networks"][
                f"{target.project}_{target.offline_network}"
            ]["IPAddress"] = "172.29.3.99"
            snapshot.mongo_ips[target.offline_network] = "172.29.3.99"
        return {"ok": True, "kind": "connected", "error": None}

    monkeypatch.setattr(adapter, "_snapshot", snapshot_now)
    monkeypatch.setattr(adapter, "_require_probe", connected_probe)

    with pytest.raises(IsolationError, match="topology changed|IP changed"):
        asyncio.run(adapter.probe_offline_allowed())


def test_docker_commands_are_project_scoped_and_have_operation_timeout(tmp_path):
    target = make_target(tmp_path)
    runner = FakeRunner()
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)

    command = adapter._compose("ps", "--all", "--quiet", "mongo")

    assert command[:8] == [
        "docker", "compose", "--project-directory", str(tmp_path.resolve()),
        "-p", target.project, "-f", str(target.compose_file.resolve()),
    ][:8]
    assert command[8:12] == ["--profile", "controller", "--profile", "offline"]
    assert command[-3:] == ["--all", "--quiet", "mongo"]
    assert target.operation_timeout_seconds == 3


def test_preflight_rejects_missing_or_ambiguous_compose_service_before_mutation(tmp_path):
    target = make_target(tmp_path)
    runner = FakeRunner("")
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)

    with pytest.raises(IsolationError, match="exactly one"):
        asyncio.run(adapter.preflight())

    assert len(runner.commands) == 1
    assert runner.commands[0][2] is False


def test_effective_initial_allowlist_accepts_only_expected_members_and_volume(tmp_path):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot = make_snapshot(target)

    adapter._validate_snapshot(snapshot, "initial")

    snapshot.networks[target.writer_network]["Containers"]["unexpected-container"] = {}
    with pytest.raises(IsolationError, match="unexpected or missing member"):
        adapter._validate_snapshot(snapshot, "initial")


def test_explicit_writer_routes_are_accepted_but_unlisted_routes_fail_closed(tmp_path):
    base = make_target(tmp_path)
    target = IsolationTarget(
        **{
            **base.__dict__,
            "writer_network_allowlist": {
                "writer": ("writers", "app_net"),
                "restart_probe": ("writers",),
            },
        }
    )
    snapshot = make_snapshot(target)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())

    adapter._validate_snapshot(snapshot, "initial")

    snapshot.containers["writer"]["NetworkSettings"]["Networks"][
        f"{target.project}_proxy_internal"
    ] = {"IPAddress": "172.29.5.10"}
    with pytest.raises(IsolationError, match="unexpected network route"):
        adapter._validate_snapshot(snapshot, "initial")


def test_writer_extra_declared_network_cannot_become_an_alternate_mongo_route(tmp_path):
    base = make_target(tmp_path)
    target = IsolationTarget(
        **{
            **base.__dict__,
            "writer_network_allowlist": {
                "writer": ("writers", "app_net"),
                "restart_probe": ("writers",),
            },
        }
    )
    snapshot = make_snapshot(target)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    mongo = snapshot.containers[target.mongo_service]
    mongo["NetworkSettings"]["Networks"][f"{target.project}_app_net"] = {
        "IPAddress": "172.29.5.2"
    }
    snapshot.networks["app_net"]["Containers"][mongo["Id"]] = {}

    with pytest.raises(IsolationError, match="MongoDB network allowlist mismatch"):
        adapter._validate_snapshot(snapshot, "initial")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("published_port", "host-published port"),
        ("wrong_volume", "/data/db"),
        ("extra_mongo_network", "MongoDB network allowlist mismatch"),
        ("host_network_mode", "alternate host/container"),
        ("writable_extra_mount", "unexpected writable mount"),
    ],
)
def test_preconditions_fail_closed_on_alternate_paths_or_volume(change, message, tmp_path):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(target, runner=FakeRunner())
    snapshot = make_snapshot(target)
    mongo = snapshot.containers[target.mongo_service]
    if change == "published_port":
        mongo["NetworkSettings"]["Ports"]["27017/tcp"] = [
            {"HostIp": "0.0.0.0", "HostPort": "27017"}
        ]
    elif change == "wrong_volume":
        mongo["Mounts"][0]["Name"] = "preserved_mongo_data"
    elif change == "extra_mongo_network":
        name = f"{target.project}_unexpected"
        mongo["NetworkSettings"]["Networks"][name] = {"IPAddress": "172.30.0.2"}
    elif change == "host_network_mode":
        mongo["HostConfig"]["NetworkMode"] = "host"
    elif change == "writable_extra_mount":
        mongo["Mounts"].append(
            {"Destination": "/extra", "RW": True, "Type": "bind"}
        )

    with pytest.raises(IsolationError, match=message):
        adapter._validate_snapshot(snapshot, "initial")


@pytest.mark.parametrize(
    "result",
    [
        {"ok": False, "kind": "unexpected_mongo_error", "error": "OperationFailure"},
        {"ok": False, "kind": "connectivity_denied", "error": "OperationFailure"},
        {"ok": False, "kind": "connectivity_denied", "error": "ConfigurationError"},
        {"ok": True, "kind": "connected"},
        {"ok": 0, "kind": "connectivity_denied", "error": "ConnectionFailure"},
    ],
)
def test_negative_probe_rejects_auth_config_success_and_malformed_results(
    result, tmp_path
):
    target = make_target(tmp_path)
    adapter = MongoNetworkIsolationAdapter(
        target, runner=FakeRunner(json.dumps(result))
    )

    with pytest.raises(IsolationError, match="negative probe|strict boolean status"):
        asyncio.run(
            adapter._require_probe(
                "writer", "ping", "unique", expected="connectivity_denied"
            )
        )


def test_positive_probe_requires_a_real_success_result(tmp_path):
    target = make_target(tmp_path)
    runner = FakeRunner(json.dumps({"ok": True, "kind": "connected"}))
    runner.env = {"MONGO_URI": "mongodb://backup:private@mongo:27017/lab"}
    adapter = MongoNetworkIsolationAdapter(
        target, runner=runner
    )
    adapter._resource_ids[target.offline_service] = "a" * 64

    response = asyncio.run(
        adapter._require_probe("offline_client", "ping", "positive", expected="connected")
    )

    assert response == {"ok": True, "kind": "connected", "error": None}


def test_ambiguous_mutation_blocks_followup_without_compensating_network_restore(tmp_path):
    target = make_target(tmp_path)
    runner = FakeRunner(AmbiguousDockerOperation("timeout after request"))
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)

    with pytest.raises(AmbiguousDockerOperation):
        asyncio.run(adapter._mutate(("docker", "network", "disconnect", "net", "mongo")))
    with pytest.raises(IsolationError, match="blocked"):
        asyncio.run(adapter._mutate(("docker", "network", "connect", "net", "mongo")))

    assert len(runner.commands) == 1
    assert "connect" not in runner.commands[0][0]


def test_runner_timeout_for_a_mutation_is_ambiguous_not_a_rollback(tmp_path):
    runner = DockerCommandRunner(env={})

    with pytest.raises(AmbiguousDockerOperation, match="outcome is unknown"):
        asyncio.run(
            runner.run(
                (sys.executable, "-c", "import time; time.sleep(2)"),
                timeout=0.05,
                mutating=True,
            )
        )


def test_evidence_envelope_is_strict_and_never_authorizes_mutation():
    result = Evidence(
        "quarantine_network",
        verified=True,
        simulated=False,
        details={
            "all_writer_routes_blocked": True,
            "existing_sessions_blocked": True,
            "external_writers_enumerated": True,
        },
    )

    assert result.verified is True
    assert result.simulated is False
    assert not hasattr(result, "safe_to_mutate")


def test_inspect_connections_rejects_captured_residual_hello_clients_with_sanitized_evidence(
    tmp_path,
):
    # Observed from the disposable lab after network isolation: MongoDB
    # currentOp reports PyMongo's long-polling hello monitor sockets from
    # writer containers as active operations. The controller-subnet addresses
    # were also observed in the earlier failing run.
    clients = [
        "172.23.0.2:34398",
        "172.23.0.3:54086",
        "172.22.0.3:37992",
        "172.24.0.3:38006",
    ]
    target = make_target(tmp_path)
    snapshot = make_snapshot(target)
    mongo = snapshot.containers[target.mongo_service]
    mongo["NetworkSettings"]["Networks"] = {
        f"{target.project}_{target.offline_network}": {"IPAddress": "172.24.0.2"}
    }
    snapshot.networks[target.writer_network]["Containers"].pop(mongo["Id"])
    snapshot.networks[target.controller_network]["Containers"].pop(mongo["Id"])
    snapshot.networks[target.offline_network]["Containers"][mongo["Id"]] = {}
    snapshot.containers[target.offline_service]["State"]["Status"] = "running"
    snapshot.networks[target.offline_network]["Containers"][
        snapshot.containers[target.offline_service]["Id"]
    ] = {}
    snapshot.containers[target.offline_service]["NetworkSettings"]["Networks"][
        f"{target.project}_{target.offline_network}"
    ] = {"IPAddress": "172.24.0.3"}
    snapshot.mongo_ips[target.offline_network] = "172.24.0.2"
    inspector_uri = (
        "mongodb://pdf_mongo_inspector:inspector-secret@mongo:27017/admin"
        "?authSource=admin&directConnection=true"
    )
    runner = FakeRunner(
        json.dumps(
            {
                "ok": True,
                "kind": "census",
                "scope": "active_operations_only",
                "clients": clients,
            }
        )
    )
    runner.env = {"STAGE6_INSPECTOR_URI": inspector_uri}
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)
    adapter._stage = "offline"
    adapter._resource_ids[target.offline_service] = "c" * 64

    async def offline_snapshot():
        return snapshot

    adapter._snapshot = offline_snapshot

    with pytest.raises(IsolationError) as failure:
        asyncio.run(adapter.inspect_connections())

    message = str(failure.value)
    assert "observed=['172.22.0.3', '172.23.0.2', '172.23.0.3', '172.24.0.3']" in message
    assert "allowed=['127.0.0.1', '172.24.0.3', '::1']" in message
    assert "unexpected=['172.22.0.3', '172.23.0.2', '172.23.0.3']" in message
    assert runner.commands[0][0][:9] == (
        "docker",
        "exec",
        "--env",
        "MONGO_URI",
        "c" * 64,
        "python",
        "/lab/probe.py",
        "once",
        "census",
    )
    assert runner.commands[0][0][9].startswith("census-")
    assert runner.commands[0][2] is False
    assert inspector_uri not in runner.commands[0][0]


def test_inspect_connections_rejects_non_inspector_identity_before_docker(tmp_path):
    target = make_target(tmp_path)
    runner = FakeRunner(
        json.dumps(
            {
                "ok": True,
                "kind": "census",
                "scope": "active_operations_only",
                "clients": [],
            }
        )
    )
    runner.env = {
        "STAGE6_INSPECTOR_URI":
            "mongodb://pdf_ms3_app:application-secret@mongo:27017/admin"
            "?authSource=admin&directConnection=true"
    }
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)
    adapter._stage = "offline"
    adapter._resource_ids[target.offline_service] = "c" * 64

    with pytest.raises(IsolationError, match="inspector identity"):
        asyncio.run(adapter.inspect_connections())

    assert runner.commands == []
