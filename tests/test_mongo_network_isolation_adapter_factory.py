"""RED contract for assembling the external administrative infrastructure adapter."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import scripts.mongo_network_isolation as isolation


class RecordingRunner:
    def __init__(self):
        self.calls = []

    async def run(self, argv, *, timeout, mutating=False):
        self.calls.append((tuple(argv), timeout, mutating))
        return ""


def target_config(project_directory: Path, compose_file: Path, project="fixture-admin"):
    return {
        "project": project,
        "project_directory": project_directory,
        "compose_file": compose_file,
        "mongo_service": "fixture_mongo",
        "mongo_volume": "fixture_mongo_data",
        "writer_network": "fixture_writers",
        "controller_network": "fixture_control",
        "offline_network": "fixture_offline",
        "external_network": "fixture_external",
        "writer_services": ("fixture_writer",),
        "writer_network_allowlist": {
            "fixture_writer": ("fixture_writers",),
        },
        "external_services": ("fixture_external_writer",),
        "controller_service": "fixture_controller",
        "offline_service": "fixture_offline_client",
        "probe_command": ("python", "/fixture/probe.py"),
        "persistent_probe_services": ("fixture_writer",),
        "mongo_auxiliary_volume_mounts": (),
        "compose_profiles": ("fixture-controller", "fixture-offline"),
        "operation_timeout_seconds": 5,
    }


def compose_inventory(project, project_directory, compose_file):
    return {
        "project": project,
        "project_directory": project_directory,
        "compose_file": compose_file,
        "services": {
            "fixture_mongo",
            "fixture_writer",
            "fixture_external_writer",
            "fixture_controller",
            "fixture_offline_client",
        },
        "networks": {
            "fixture_writers",
            "fixture_control",
            "fixture_offline",
            "fixture_external",
        },
        "volumes": {"fixture_mongo_data"},
    }


def build_adapter(config, inventory, runner):
    factory = getattr(
        isolation, "build_mongo_network_isolation_adapter", None
    )
    assert callable(factory), (
        "scripts.mongo_network_isolation."
        "build_mongo_network_isolation_adapter is not implemented"
    )
    return factory(config, compose_inventory=inventory, runner=runner)


def test_factory_reuses_target_builder_and_injects_runner_without_docker_calls(
    tmp_path, monkeypatch
):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file, "fixture-alternate-project")
    inventory = compose_inventory(config["project"], tmp_path, compose_file)
    runner = RecordingRunner()
    target_builder = isolation.build_isolation_target
    builder_calls = []

    def tracked_builder(received_config, *, compose_inventory):
        builder_calls.append((received_config, compose_inventory))
        return target_builder(
            received_config, compose_inventory=compose_inventory
        )

    monkeypatch.setattr(isolation, "build_isolation_target", tracked_builder)

    adapter = build_adapter(config, inventory, runner)

    assert isinstance(adapter, isolation.MongoNetworkIsolationAdapter)
    assert isinstance(adapter.target, isolation.IsolationTarget)
    assert adapter.target.project == "fixture-alternate-project"
    assert adapter.target.project_directory == tmp_path.resolve()
    assert adapter.target.compose_file == compose_file.resolve()
    assert adapter.target.mongo_service == "fixture_mongo"
    assert adapter.target.mongo_volume == "fixture_mongo_data"
    assert len(builder_calls) == 1
    assert builder_calls[0] == (config, inventory)
    assert adapter.runner is runner
    assert runner.calls == []


@pytest.mark.parametrize("invalid", ["configuration", "inventory"])
def test_factory_fails_closed_before_any_runner_operation(tmp_path, invalid):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    inventory = compose_inventory(config["project"], tmp_path, compose_file)
    if invalid == "configuration":
        del config["project"]
    else:
        inventory["project"] = "fixture-other-project"
    runner = RecordingRunner()

    with pytest.raises((KeyError, TypeError, ValueError)):
        build_adapter(config, inventory, runner)

    assert runner.calls == []


def test_factory_requires_an_explicit_runner(tmp_path):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    inventory = compose_inventory(config["project"], tmp_path, compose_file)
    factory = getattr(
        isolation, "build_mongo_network_isolation_adapter", None
    )
    assert callable(factory), (
        "scripts.mongo_network_isolation."
        "build_mongo_network_isolation_adapter is not implemented"
    )

    with pytest.raises(TypeError):
        factory(config, compose_inventory=inventory)


def test_factory_result_exposes_offline_endpoint_as_public_evidence(
    tmp_path, monkeypatch
):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    runner = RecordingRunner()
    adapter = build_adapter(
        config,
        compose_inventory(config["project"], tmp_path, compose_file),
        runner,
    )
    # Model the already-preflighted offline state. These private fields are
    # test setup only; the consumer reads the endpoint from public Evidence.
    adapter._stage = "offline"
    adapter._mongo_ips[config["offline_network"]] = "172.29.3.10"
    adapter._window_identity = ("verified-window",)
    endpoint = {
        "host": "172.29.3.10",
        "port": 27017,
        "container_id": "a" * 64,
        "project": config["project"],
        "network": config["offline_network"],
        "network_name": f"{config['project']}_{config['offline_network']}",
        "network_id": "b" * 64,
        "volume": f"{config['project']}_{config['mongo_volume']}",
        "volume_driver": "local",
        "volume_scope": "local",
    }
    monkeypatch.setattr(
        adapter,
        "validate_window",
        AsyncMock(
            return_value=isolation.Evidence(
                "validate_window",
                True,
                False,
                {"mongo_endpoint": endpoint},
            )
        ),
    )
    monkeypatch.setattr(
        adapter,
        "_snapshot",
        AsyncMock(
            return_value=SimpleNamespace(
                mongo_ips={config["offline_network"]: "172.29.3.10"}
            )
        ),
    )
    monkeypatch.setattr(adapter, "_validate_snapshot", MagicMock())
    monkeypatch.setattr(adapter, "_window_fingerprint", MagicMock(return_value=adapter._window_identity))
    monkeypatch.setattr(adapter, "_mongo_endpoint", MagicMock(return_value=endpoint))
    monkeypatch.setattr(
        adapter,
        "_require_probe",
        AsyncMock(return_value={"ok": True, "kind": "connected", "error": None}),
    )

    evidence = asyncio.run(adapter.probe_offline_allowed())

    assert evidence.operation == "probe_offline_allowed"
    assert evidence.verified is True
    assert evidence.simulated is False
    assert evidence.details["mongo_ip"] == "172.29.3.10"
    assert evidence.details["mongo_endpoint"] == endpoint
    assert not hasattr(evidence, "safe_to_mutate")
    assert runner.calls == []
