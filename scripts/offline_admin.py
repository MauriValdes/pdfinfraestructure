"""External-process composition for the offline infrastructure adapter.

This module deliberately contains no CLI and owns no offline-maintenance
lifecycle. The injected runtime remains responsible for its own lock, journal,
window, Mongo client, and reconciliation resources.
"""

from __future__ import annotations

import json
import os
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
