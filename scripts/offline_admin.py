"""External-process composition for the offline infrastructure adapter.

This module deliberately contains no CLI and owns no offline-maintenance
lifecycle. The injected runtime remains responsible for its own lock, journal,
window, Mongo client, and reconciliation resources.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import TypeVar

from scripts.mongo_network_isolation import (
    CommandRunner,
    IsolationError,
    MongoNetworkIsolationAdapter,
    build_mongo_network_isolation_adapter,
)


_Result = TypeVar("_Result")


def build_operator_callbacks(
    *,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], object] | None = None,
) -> tuple[
    Callable[[dict], Awaitable[None]],
    Callable[[str, dict[str, str], str], Awaitable[bool]],
]:
    """Create async JSON presentation and one-candidate console approval callbacks.

    Approval is a single-use, exact token bound to the A2 report, candidate,
    and action. The callbacks intentionally provide no approve-all path.
    """
    consumed: set[tuple[str, str, str]] = set()

    def write(message: str) -> None:
        if output_fn is None:
            print(message, file=sys.stdout, flush=True)
        else:
            output_fn(message)

    def is_token(value: object) -> bool:
        return (
            isinstance(value, str)
            and bool(value)
            and len(value.split()) == 1
        )

    async def present(report: dict) -> None:
        if not isinstance(report, dict) or not is_token(report.get("report_id")):
            raise ValueError("offline inventory report has no explicit report_id")
        items = report.get("items")
        if not isinstance(items, list):
            raise ValueError("offline inventory report has no candidate list")
        for item in items:
            if not isinstance(item, dict) or not is_token(item.get("candidate_id")):
                raise ValueError("offline inventory contains an unidentified candidate")
        write(json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False))

    async def approve(
        report_id: str, candidate: dict[str, str], action: str
    ) -> bool:
        if (
            not is_token(report_id)
            or not isinstance(candidate, dict)
            or not is_token(candidate.get("candidate_id"))
            or not is_token(action)
        ):
            raise ValueError("offline approval identity is incomplete")

        identity = (report_id, candidate["candidate_id"], action)
        if identity in consumed:
            raise ValueError("offline approval token was reused")

        expected = ("APPROVE", *identity)
        declined = ("DECLINE", *identity)
        prompt = (
            "Individual decision for "
            f"report={report_id} candidate={candidate['candidate_id']} action={action}. "
            "Enter exactly: "
            f"{' '.join(expected)} "
            "or the corresponding DECLINE token: "
            f"{' '.join(declined)}"
        )
        reader = input if input_fn is None else input_fn
        response = await asyncio.to_thread(reader, prompt)
        if not isinstance(response, str):
            raise ValueError("offline approval response must be a text token")
        fields = tuple(response.split())
        if fields == expected:
            consumed.add(identity)
            return True
        if fields == declined:
            consumed.add(identity)
            return False
        raise ValueError(
            "offline approval token is absent, malformed, ambiguous, or bound "
            "to another report, candidate, or action"
        )

    return present, approve


def _compose_selection(config: Mapping[str, object]) -> tuple[str, Path, Path, object, tuple[str, ...]]:
    """Extract only the explicit values needed to render the selected Compose model."""
    try:
        project = config["project"]
        project_directory_value = config["project_directory"]
        compose_file_value = config["compose_file"]
        timeout = config["operation_timeout_seconds"]
        profiles_value = config["compose_profiles"]
    except (KeyError, TypeError):
        raise IsolationError("project, Compose paths, timeout, and profiles must be explicit") from None

    if not isinstance(project, str) or not project:
        raise IsolationError("Compose project selection is invalid")
    if not isinstance(project_directory_value, (str, os.PathLike)):
        raise IsolationError("Compose project directory must be an absolute path")
    if not isinstance(compose_file_value, (str, os.PathLike)):
        raise IsolationError("Compose file must be an absolute path")
    project_directory = Path(project_directory_value)
    compose_file = Path(compose_file_value)
    if not project_directory.is_absolute() or not compose_file.is_absolute():
        raise IsolationError("Compose project directory and file must be absolute paths")
    if not isinstance(profiles_value, (tuple, list)) or any(
        not isinstance(profile, str) or not profile for profile in profiles_value
    ):
        raise IsolationError("Compose profiles must be an explicit sequence of names")
    return (
        project,
        project_directory.resolve(),
        compose_file.resolve(),
        timeout,
        tuple(profiles_value),
    )


def _extract_compose_inventory(output: object):
    """Return only resource names from Compose JSON; never retain its raw values."""
    if not isinstance(output, str):
        return None
    try:
        rendered = json.loads(output)
    except (TypeError, ValueError):
        return None
    if not isinstance(rendered, dict):
        return None

    project = rendered.get("name")
    services = rendered.get("services")
    networks = rendered.get("networks")
    volumes = rendered.get("volumes")
    if (
        not isinstance(project, str)
        or not project
        or not isinstance(services, dict)
        or not isinstance(networks, dict)
        or not isinstance(volumes, dict)
    ):
        return None

    service_names = tuple(services)
    network_names = tuple(networks)
    volume_names = tuple(volumes)
    if any(
        not names
        or any(not isinstance(name, str) or not name for name in names)
        for names in (service_names, network_names, volume_names)
    ):
        return None
    return project, service_names, network_names, volume_names


async def run_offline_administration(
    config: Mapping[str, object],
    *,
    runner: CommandRunner,
    runtime: Callable[[MongoNetworkIsolationAdapter], Awaitable[_Result]],
) -> _Result:
    """Render and validate a selected Compose project, then inject its adapter.

    Compose rendering is read-only. Cancellation and ambiguous outcomes are
    propagated unchanged; this function never attempts Docker compensation.
    """
    if not isinstance(config, Mapping):
        raise IsolationError("administrative target configuration must be a mapping")
    project, project_directory, compose_file, timeout, profiles = _compose_selection(config)
    command = [
        "docker",
        "compose",
        "--project-directory",
        str(project_directory),
        "-p",
        project,
        "-f",
        str(compose_file),
    ]
    for profile in profiles:
        command.extend(("--profile", profile))
    command.extend(("config", "--format", "json"))

    compose_output = await runner.run(command, timeout=timeout, mutating=False)
    extracted = _extract_compose_inventory(compose_output)
    del compose_output
    if extracted is None:
        raise ValueError("Compose configuration response is invalid or incomplete")

    effective_project, services, networks, volumes = extracted
    inventory = {
        "project": effective_project,
        "project_directory": project_directory,
        "compose_file": compose_file,
        "services": services,
        "networks": networks,
        "volumes": volumes,
    }
    adapter = build_mongo_network_isolation_adapter(
        config,
        compose_inventory=inventory,
        runner=runner,
    )
    return await runtime(adapter)


async def run_offline_reconciliation_administration(
    config: Mapping[str, object],
    *,
    offline_runtime_config,
    controller_settings,
    present: Callable[..., Awaitable[None]],
    approve: Callable[..., Awaitable[bool]],
    max_inventory_items: int,
    association_lease_seconds: int,
    runner: CommandRunner,
    client_factory=None,
):
    """Compose A2's real reconciliation runtime with the selected B adapter.

    ``offline_runtime_config`` and ``controller_settings`` are the concrete
    A2 ``OfflineRuntimeConfig`` and ``OfflineSettings`` objects. MS3 remains a
    runtime dependency of the external Linux/WSL administrative process.
    """
    runtime_module = importlib.import_module(
        "src.maintenance.offline_runtime"
    )
    runtime_factory = getattr(
        runtime_module, "build_offline_reconciliation_runtime", None
    )
    if not callable(runtime_factory):
        raise ImportError(
            "pdfcrudservice A2 runtime factory is unavailable in this process"
        )

    runtime_options = {
        "controller_settings": controller_settings,
        "present": present,
        "approve": approve,
        "max_inventory_items": max_inventory_items,
        "association_lease_seconds": association_lease_seconds,
    }
    if client_factory is not None:
        runtime_options["client_factory"] = client_factory
    runtime = runtime_factory(offline_runtime_config, **runtime_options)
    if not callable(runtime):
        raise TypeError("A2 offline reconciliation factory returned no runtime callable")

    return await run_offline_administration(
        config,
        runner=runner,
        runtime=runtime,
    )
