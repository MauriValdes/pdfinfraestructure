import asyncio
import json
import sys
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
        **{name: (target.writer_network,) for name in target.writer_services},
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
            snapshot.networks[target.writer_network]["Containers"].pop(
                container["Id"]
            )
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
    adapter = MongoNetworkIsolationAdapter(
        target, runner=FakeRunner(json.dumps({"ok": True, "kind": "connected"}))
    )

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
    adapter = MongoNetworkIsolationAdapter(target, runner=runner)
    adapter._stage = "offline"

    async def offline_snapshot():
        return snapshot

    adapter._snapshot = offline_snapshot

    with pytest.raises(IsolationError) as failure:
        asyncio.run(adapter.inspect_connections())

    message = str(failure.value)
    assert "observed=['172.22.0.3', '172.23.0.2', '172.23.0.3', '172.24.0.3']" in message
    assert "allowed=['127.0.0.1', '172.24.0.3', '::1']" in message
    assert "unexpected=['172.22.0.3', '172.23.0.2', '172.23.0.3']" in message
    assert "census" in runner.commands[0][0]
    assert runner.commands[0][2] is False
