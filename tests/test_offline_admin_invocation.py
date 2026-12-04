"""RED contract for the external administrative composition entry point."""

import asyncio
import importlib
import json
from pathlib import Path

import pytest

import scripts.mongo_network_isolation as isolation


class ScriptedRunner:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def run(self, argv, *, timeout, mutating=False):
        self.calls.append((tuple(argv), timeout, mutating))
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


class RuntimeDouble:
    def __init__(self, *, result=None, error=None):
        self.result = result
        self.error = error
        self.adapters = []
        self.calls_at_handoff = []
        self.runner = None

    async def __call__(self, adapter):
        self.adapters.append(adapter)
        self.calls_at_handoff.append(len(self.runner.calls))
        if self.error is not None:
            raise self.error
        return self.result


def target_config(project_directory: Path, compose_file: Path):
    return {
        "project": "fixture-external-admin",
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
        "operation_timeout_seconds": 7,
    }


def compose_config(project="fixture-external-admin", *, include_resources=True):
    services = {
        "fixture_mongo": {
            "environment": {"MONGO_URI": "mongodb://user:fixture-secret@mongo/db"}
        },
        "fixture_writer": {},
        "fixture_external_writer": {},
        "fixture_controller": {"profiles": ["fixture-controller"]},
        "fixture_offline_client": {"profiles": ["fixture-offline"]},
    }
    networks = {
        "fixture_writers": {},
        "fixture_control": {},
        "fixture_offline": {"internal": True},
        "fixture_external": {"internal": True},
    }
    volumes = {"fixture_mongo_data": {}}
    if not include_resources:
        del services["fixture_writer"]
    return json.dumps(
        {
            "name": project,
            "services": services,
            "networks": networks,
            "volumes": volumes,
        }
    )


def load_invoker():
    try:
        module = importlib.import_module("scripts.offline_admin")
    except ModuleNotFoundError:
        pytest.fail("scripts.offline_admin external invocation module is not implemented")
    invoker = getattr(module, "run_offline_administration", None)
    assert callable(invoker), (
        "scripts.offline_admin.run_offline_administration is not implemented"
    )
    return module, invoker


def test_invocation_renders_selected_compose_read_only_and_hands_off_factory_adapter(
    tmp_path, monkeypatch
):
    compose_file = tmp_path / "selected-compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    runner = ScriptedRunner(compose_config())
    result = object()
    runtime = RuntimeDouble(result=result)
    runtime.runner = runner
    target_factory = isolation.build_mongo_network_isolation_adapter
    factory_calls = []

    def tracked_factory(received_config, *, compose_inventory, runner):
        factory_calls.append((received_config, compose_inventory, runner))
        return target_factory(
            received_config,
            compose_inventory=compose_inventory,
            runner=runner,
        )

    monkeypatch.setattr(isolation, "build_mongo_network_isolation_adapter", tracked_factory)
    module, invoker = load_invoker()
    if hasattr(module, "build_mongo_network_isolation_adapter"):
        monkeypatch.setattr(
            module, "build_mongo_network_isolation_adapter", tracked_factory
        )

    returned = asyncio.run(
        invoker(config, runner=runner, runtime=runtime)
    )

    assert returned is result
    assert len(runtime.adapters) == 1
    adapter = runtime.adapters[0]
    assert isinstance(adapter, isolation.MongoNetworkIsolationAdapter)
    assert adapter.target.project == config["project"]
    assert adapter.target.project_directory == tmp_path.resolve()
    assert adapter.target.compose_file == compose_file.resolve()
    assert len(factory_calls) == 1
    assert factory_calls[0][0] is config
    assert factory_calls[0][2] is runner
    assert runtime.calls_at_handoff == [1]
    assert len(runner.calls) == 1
    argv, timeout, mutating = runner.calls[0]
    assert argv[:8] == (
        "docker",
        "compose",
        "--project-directory",
        str(tmp_path.resolve()),
        "-p",
        config["project"],
        "-f",
        str(compose_file.resolve()),
    )
    assert "--profile" in argv
    assert argv[-3:] == ("config", "--format", "json")
    assert timeout == config["operation_timeout_seconds"]
    assert mutating is False
    assert "fixture-secret" not in repr(adapter.target)
    assert "fixture-secret" not in repr(returned)


@pytest.mark.parametrize(
    "failure",
    [
        isolation.DockerCommandError("sanitized Compose command failure"),
        TimeoutError("Compose config timed out"),
        isolation.AmbiguousDockerOperation("Compose config outcome unknown"),
    ],
)
def test_compose_runner_failure_is_propagated_without_runtime_or_compensation(
    tmp_path, failure
):
    compose_file = tmp_path / "selected-compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    runner = ScriptedRunner(failure)
    runtime = RuntimeDouble()
    runtime.runner = runner
    _, invoker = load_invoker()

    with pytest.raises(type(failure)) as caught:
        asyncio.run(invoker(config, runner=runner, runtime=runtime))

    assert caught.value is failure
    assert runtime.adapters == []
    assert len(runner.calls) == 1
    assert runner.calls[0][2] is False


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(
            '{"name":"fixture-external-admin","password":"fixture-secret"',
            id="malformed-json-containing-secret",
        ),
        pytest.param(
            json.dumps(
                {
                    "name": "fixture-external-admin",
                    "services": [],
                    "networks": {},
                    "volumes": {},
                }
            ),
            id="invalid-rendered-schema",
        ),
        pytest.param(
            compose_config(include_resources=False),
            id="missing-target-service",
        ),
        pytest.param(
            compose_config(project="fixture-other-project"),
            id="wrong-effective-project",
        ),
    ],
)
def test_invalid_render_or_incomplete_inventory_fails_closed_without_secret_diagnostics(
    tmp_path, response
):
    compose_file = tmp_path / "selected-compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    runner = ScriptedRunner(response)
    runtime = RuntimeDouble()
    runtime.runner = runner
    _, invoker = load_invoker()

    with pytest.raises((ValueError, TypeError, KeyError)) as caught:
        asyncio.run(invoker(config, runner=runner, runtime=runtime))

    assert "fixture-secret" not in str(caught.value)
    assert runtime.adapters == []
    assert len(runner.calls) == 1
    assert runner.calls[0][2] is False


@pytest.mark.parametrize(
    "failure",
    [
        isolation.AmbiguousDockerOperation("runtime mutation outcome unknown"),
        asyncio.CancelledError(),
    ],
)
def test_runtime_ambiguity_or_cancellation_propagates_without_rollback(
    tmp_path, failure
):
    compose_file = tmp_path / "selected-compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    runner = ScriptedRunner(compose_config())
    runtime = RuntimeDouble(error=failure)
    runtime.runner = runner
    _, invoker = load_invoker()

    with pytest.raises(type(failure)) as caught:
        asyncio.run(invoker(config, runner=runner, runtime=runtime))

    assert caught.value is failure
    assert len(runtime.adapters) == 1
    assert runtime.calls_at_handoff == [1]
    assert len(runner.calls) == 1
    assert runner.calls[0][2] is False


def test_reconciliation_composition_uses_a2_factory_and_hands_runtime_to_invoker(
    tmp_path, monkeypatch
):
    import sys
    from types import ModuleType

    compose_file = tmp_path / "selected-compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    runner = ScriptedRunner(compose_config())
    runtime_config = object()
    controller_settings = object()
    present = object()
    approve = object()
    client_factory = object()
    runtime_result = {"status": "reported"}
    calls = []
    adapter_seen = []

    def build_offline_reconciliation_runtime(
        received_config,
        *,
        controller_settings,
        present,
        approve,
        max_inventory_items,
        association_lease_seconds,
        client_factory,
    ):
        calls.append(
            (
                received_config,
                controller_settings,
                present,
                approve,
                max_inventory_items,
                association_lease_seconds,
                client_factory,
            )
        )

        async def runtime(adapter):
            adapter_seen.append(adapter)
            return runtime_result

        return runtime

    root = ModuleType("src")
    maintenance = ModuleType("src.maintenance")
    runtime_module = ModuleType("src.maintenance.offline_runtime")
    runtime_module.build_offline_reconciliation_runtime = (
        build_offline_reconciliation_runtime
    )
    monkeypatch.setitem(sys.modules, "src", root)
    monkeypatch.setitem(sys.modules, "src.maintenance", maintenance)
    monkeypatch.setitem(
        sys.modules, "src.maintenance.offline_runtime", runtime_module
    )

    module, _ = load_invoker()
    compose_runtime = getattr(
        module, "run_offline_reconciliation_administration", None
    )
    assert callable(compose_runtime), (
        "external A2 reconciliation composition is not implemented"
    )
    returned = asyncio.run(
        compose_runtime(
            config,
            offline_runtime_config=runtime_config,
            controller_settings=controller_settings,
            present=present,
            approve=approve,
            max_inventory_items=17,
            association_lease_seconds=23,
            client_factory=client_factory,
            runner=runner,
        )
    )

    assert returned is runtime_result
    assert calls == [
        (
            runtime_config,
            controller_settings,
            present,
            approve,
            17,
            23,
            client_factory,
        )
    ]
    assert len(adapter_seen) == 1
    assert isinstance(adapter_seen[0], isolation.MongoNetworkIsolationAdapter)
    assert len(runner.calls) == 1


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("reconciliation runtime failure"),
        asyncio.CancelledError(),
    ],
    ids=["runtime-error", "cancellation"],
)
def test_reconciliation_composition_propagates_runtime_errors_without_compensation(
    tmp_path, monkeypatch, failure
):
    import sys
    from types import ModuleType

    compose_file = tmp_path / "selected-compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    runner = ScriptedRunner(compose_config())
    observed = []

    def build_offline_reconciliation_runtime(*_args, **_kwargs):
        async def runtime(adapter):
            observed.append(adapter)
            raise failure

        return runtime

    root = ModuleType("src")
    maintenance = ModuleType("src.maintenance")
    runtime_module = ModuleType("src.maintenance.offline_runtime")
    runtime_module.build_offline_reconciliation_runtime = (
        build_offline_reconciliation_runtime
    )
    monkeypatch.setitem(sys.modules, "src", root)
    monkeypatch.setitem(sys.modules, "src.maintenance", maintenance)
    monkeypatch.setitem(
        sys.modules, "src.maintenance.offline_runtime", runtime_module
    )

    module, _ = load_invoker()
    compose_runtime = getattr(
        module, "run_offline_reconciliation_administration", None
    )
    assert callable(compose_runtime), (
        "external A2 reconciliation composition is not implemented"
    )
    with pytest.raises(type(failure)) as caught:
        asyncio.run(
            compose_runtime(
                config,
                offline_runtime_config=object(),
                controller_settings=object(),
                present=lambda _report: None,
                approve=lambda *_args: False,
                max_inventory_items=1,
                association_lease_seconds=1,
                runner=runner,
            )
        )

    assert caught.value is failure
    assert len(observed) == 1
    assert len(runner.calls) == 1
    assert all(call[2] is False for call in runner.calls)
