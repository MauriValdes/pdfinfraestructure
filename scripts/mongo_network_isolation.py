"""Fail-closed Docker Compose adapter for effective MongoDB network isolation.

This module only changes Docker networking and restart policies. It never
restarts MongoDB, drains application work, restores writer access, or grants a
``safe_to_mutate`` capability.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from types import MappingProxyType
from typing import Protocol, Sequence
from urllib.parse import parse_qs, unquote, urlsplit


_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
_CONTAINER_ID = re.compile(r"^[0-9a-f]{12,64}$", re.IGNORECASE)
_LOGGER = logging.getLogger(__name__)
_CONNECTIVITY_ERRORS = {
    "AutoReconnect",
    "ConnectionFailure",
    "NetworkTimeout",
    "ServerSelectionTimeoutError",
}
_AUTHENTICATION_ERRORS = {
    "AuthenticationFailure",
    "ConfigurationError",
    "InvalidURI",
    "OperationFailure",
}
_SAFE_PROBE_ERROR_TYPES = _CONNECTIVITY_ERRORS | _AUTHENTICATION_ERRORS | {
    "AmbiguousDockerOperation",
    "DockerCommandError",
    "OSError",
    "TimeoutError",
}


class IsolationError(RuntimeError):
    """Precondition, verification, or state-machine failure."""


class ProbeFailure(IsolationError):
    """Sanitized, categorized failure from executing or validating a probe."""

    _CATEGORIES = {
        "connectivity",
        "authentication",
        "invalid_response",
        "execution",
    }

    def __init__(
        self,
        category: str,
        *,
        error_type: str | None = None,
        summary: str | None = None,
    ):
        if category not in self._CATEGORIES:
            raise ValueError("unknown probe failure category")
        if error_type not in _SAFE_PROBE_ERROR_TYPES:
            error_type = None
        self.category = category
        self.error_type = error_type
        message = f"probe_category={category}"
        if summary:
            message += f"; {summary}"
        if error_type:
            message += f"; probe_error_type={error_type}"
        super().__init__(message)


class DockerCommandError(IsolationError):
    """Docker returned an unambiguous non-zero command result."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int | None = None,
        sanitized_stderr: str = "",
    ):
        self.exit_code = exit_code
        self.sanitized_stderr = sanitized_stderr
        super().__init__(message)


class AmbiguousDockerOperation(IsolationError):
    """A Docker mutation may have taken effect; no compensating action is safe."""


class CommandRunner(Protocol):
    async def run(
        self, argv: Sequence[str], *, timeout: float, mutating: bool = False
    ) -> str: ...


@dataclass(frozen=True)
class Evidence:
    """Typed adapter evidence matching the 6.9.2 evidence envelope."""

    operation: str
    verified: bool
    simulated: bool
    details: dict


@dataclass(frozen=True)
class IsolationTarget:
    project: str
    project_directory: Path
    compose_file: Path
    mongo_service: str
    mongo_volume: str
    writer_network: str
    controller_network: str
    offline_network: str
    external_network: str
    writer_services: tuple[str, ...]
    writer_network_allowlist: Mapping[str, tuple[str, ...]]
    external_services: tuple[str, ...]
    controller_service: str
    offline_service: str
    probe_command: tuple[str, ...] = ("python", "/lab/probe.py")
    persistent_probe_services: tuple[str, ...] = ()
    mongo_auxiliary_volume_mounts: tuple[str, ...] = ()
    compose_profiles: tuple[str, ...] = ()
    operation_timeout_seconds: float = 15.0

    def __post_init__(self) -> None:
        allowlist = self.writer_network_allowlist
        if not isinstance(allowlist, Mapping):
            raise ValueError("writer network allowlist must explicitly cover every writer exactly")
        if set(allowlist) != set(self.writer_services):
            raise ValueError("writer network allowlist must explicitly cover every writer exactly")
        for service, networks in allowlist.items():
            if not isinstance(networks, (tuple, list)) or any(
                not isinstance(network, str) or not network for network in networks
            ):
                raise ValueError(f"writer network allowlist for {service} must be explicit")
        for name in (
            "project",
            "mongo_service",
            "mongo_volume",
            "writer_network",
            "controller_network",
            "offline_network",
            "external_network",
            self.controller_service,
            self.offline_service,
            *self.writer_services,
            *(
                network
                for networks in self.writer_network_allowlist.values()
                for network in networks
            ),
            *self.external_services,
            *self.persistent_probe_services,
            *self.compose_profiles,
        ):
            if not _IDENTIFIER.fullmatch(name):
                raise ValueError(f"invalid isolation identifier: {name!r}")
        if not self.writer_services or not self.external_services:
            raise ValueError("writer and external service inventories must be explicit")
        service_groups = (
            set(self.writer_services),
            set(self.external_services),
            {self.controller_service},
            {self.offline_service},
            {self.mongo_service},
        )
        flattened = [item for group in service_groups for item in group]
        if len(flattened) != len(set(flattened)):
            raise ValueError("service inventories must be disjoint")
        if set(self.persistent_probe_services) != set(self.writer_services):
            raise ValueError("every writer must have an established-session probe")
        normalized_allowlist: dict[str, tuple[str, ...]] = {}
        forbidden_writer_networks = {
            self.controller_network,
            self.offline_network,
            self.external_network,
        }
        for service in self.writer_services:
            configured = allowlist[service]
            networks = tuple(configured)
            if (
                not networks
                or len(networks) != len(set(networks))
                or self.writer_network not in networks
                or forbidden_writer_networks.intersection(networks)
            ):
                raise ValueError(
                    f"writer network allowlist for {service} is incomplete or unsafe"
                )
            normalized_allowlist[service] = networks
        networks = (
            self.writer_network,
            self.controller_network,
            self.offline_network,
            self.external_network,
        )
        if len(set(networks)) != len(networks):
            raise ValueError("writer, controller, offline, and external networks must be distinct")
        if not self.probe_command or any(not part for part in self.probe_command):
            raise ValueError("probe command must be an explicit non-empty argument vector")
        if (
            len(set(self.mongo_auxiliary_volume_mounts))
            != len(self.mongo_auxiliary_volume_mounts)
            or any(
                not path.startswith("/data/")
                or path == "/data/db"
                for path in self.mongo_auxiliary_volume_mounts
            )
        ):
            raise ValueError("Mongo auxiliary volume mounts must be unique /data paths other than /data/db")
        value = self.operation_timeout_seconds
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("operation timeout must be a finite positive number")
        if not math.isfinite(value) or value <= 0:
            raise ValueError("operation timeout must be a finite positive number")
        project_directory = Path(self.project_directory).resolve()
        compose_file = Path(self.compose_file).resolve()
        if not compose_file.is_file():
            raise ValueError("Compose file must exist")
        object.__setattr__(self, "project_directory", project_directory)
        object.__setattr__(self, "compose_file", compose_file)
        object.__setattr__(
            self, "writer_network_allowlist", MappingProxyType(normalized_allowlist)
        )


def build_isolation_target(
    config: Mapping[str, object],
    *,
    compose_inventory: Mapping[str, object],
) -> IsolationTarget:
    """Build a target only when explicit configuration matches a static Compose inventory.

    The inventory is configuration metadata, not runtime evidence. The adapter
    must still inspect Docker resources and verify effective isolation before
    any operation.
    """
    if not isinstance(config, Mapping):
        raise ValueError("isolation target configuration must be a mapping")
    target_fields = frozenset(field.name for field in fields(IsolationTarget))
    if set(config) != target_fields:
        missing = sorted(target_fields - set(config))
        unexpected = sorted(set(config) - target_fields)
        raise ValueError(
            f"isolation target configuration must be complete and unambiguous "
            f"(missing={missing}, unexpected={unexpected})"
        )

    inventory_fields = {
        "project",
        "project_directory",
        "compose_file",
        "services",
        "networks",
        "volumes",
    }
    if not isinstance(compose_inventory, Mapping) or set(compose_inventory) != inventory_fields:
        raise ValueError("Compose inventory must explicitly identify project, paths, and resources")

    def absolute_path(value: object, name: str) -> Path:
        if not isinstance(value, (str, os.PathLike)):
            raise ValueError(f"{name} must be an explicit absolute path")
        path = Path(value)
        if not path.is_absolute():
            raise ValueError(f"{name} must be an explicit absolute path")
        return path.resolve()

    project_directory = absolute_path(config["project_directory"], "project_directory")
    compose_file = absolute_path(config["compose_file"], "compose_file")
    if not project_directory.is_dir():
        raise ValueError("Compose project directory must exist")
    if compose_inventory["project"] != config["project"]:
        raise ValueError("Compose inventory project does not match selected project")
    if absolute_path(
        compose_inventory["project_directory"], "inventory project_directory"
    ) != project_directory:
        raise ValueError("Compose inventory project directory does not match selected directory")
    if absolute_path(compose_inventory["compose_file"], "inventory compose_file") != compose_file:
        raise ValueError("Compose inventory file does not match selected Compose file")

    for name in (
        "writer_services",
        "external_services",
        "probe_command",
        "persistent_probe_services",
        "mongo_auxiliary_volume_mounts",
        "compose_profiles",
    ):
        value = config[name]
        if not isinstance(value, (tuple, list)) or any(
            not isinstance(item, str) for item in value
        ):
            raise ValueError(f"{name} must be an explicit sequence of strings")

    writer_network_allowlist = config["writer_network_allowlist"]
    if (
        not isinstance(writer_network_allowlist, Mapping)
        or set(writer_network_allowlist) != set(config["writer_services"])
    ):
        raise ValueError("writer network allowlist must explicitly cover every writer exactly")
    for service, names in writer_network_allowlist.items():
        if not isinstance(names, (tuple, list)) or any(
            not isinstance(network, str) or not network for network in names
        ):
            raise ValueError(f"writer network allowlist for {service} must be explicit")

    def resource_names(value: object, name: str) -> set[str]:
        if not isinstance(value, (set, frozenset, tuple, list)):
            raise ValueError(f"Compose inventory {name} must be an explicit collection")
        names = list(value)
        if not names or any(not isinstance(item, str) or not item for item in names):
            raise ValueError(f"Compose inventory {name} must contain explicit names")
        if len(names) != len(set(names)):
            raise ValueError(f"Compose inventory {name} contains duplicate names")
        return set(names)

    services = resource_names(compose_inventory["services"], "services")
    networks = resource_names(compose_inventory["networks"], "networks")
    volumes = resource_names(compose_inventory["volumes"], "volumes")

    required_services = {
        config["mongo_service"],
        config["controller_service"],
        config["offline_service"],
        *config["writer_services"],
        *config["external_services"],
    }
    required_networks = {
        config["writer_network"],
        config["controller_network"],
        config["offline_network"],
        config["external_network"],
        *(
            network
            for names in writer_network_allowlist.values()
            for network in names
        ),
    }
    if not required_services.issubset(services):
        raise ValueError(
            f"target services are absent from selected Compose inventory: "
            f"{sorted(required_services - services)}"
        )
    if not required_networks.issubset(networks):
        raise ValueError(
            f"target networks are absent from selected Compose inventory: "
            f"{sorted(required_networks - networks)}"
        )
    if config["mongo_volume"] not in volumes:
        raise ValueError("Mongo volume is absent from selected Compose inventory")

    # IsolationTarget owns identifier, disjointness, probe, timeout and path
    # invariants; this function only binds its explicit declaration to inventory.
    return IsolationTarget(**dict(config))


class DockerCommandRunner:
    """Bounded subprocess runner; timeout/cancellation never implies rollback."""

    def __init__(
        self,
        *,
        env: dict[str, str] | None = None,
        error_evidence_path: Path | None = None,
    ):
        self.env = dict(os.environ if env is None else env)
        self.error_evidence_path = (
            Path(error_evidence_path) if error_evidence_path is not None else None
        )
        secrets_to_redact = {
            value
            for key, value in self.env.items()
            if any(part in key.upper() for part in ("PASSWORD", "SECRET", "TOKEN"))
            and value
        }
        for key, value in self.env.items():
            if "URI" not in key.upper() or not value:
                continue
            secrets_to_redact.add(value)
            try:
                parsed = urlsplit(value)
                if parsed.username:
                    secrets_to_redact.add(unquote(parsed.username))
                if parsed.password:
                    secrets_to_redact.add(unquote(parsed.password))
            except ValueError:
                continue
        self._secrets = tuple(sorted(secrets_to_redact, key=len, reverse=True))

    async def run(
        self, argv: Sequence[str], *, timeout: float, mutating: bool = False
    ) -> str:
        if not argv or any(not isinstance(part, str) or not part for part in argv):
            raise ValueError("Docker command must be a non-empty argument vector")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("Docker timeout must be a finite positive number")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Docker timeout must be a finite positive number")
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self.env,
            )
        except OSError as error:
            if mutating:
                raise AmbiguousDockerOperation(
                    f"could not establish Docker command outcome ({type(error).__name__})"
                ) from error
            raise DockerCommandError(
                f"could not run Docker command ({type(error).__name__})"
            ) from error
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
        except asyncio.TimeoutError as error:
            await self._stop_process(process)
            raise AmbiguousDockerOperation(
                f"Docker command timed out after {timeout:g}s; mutation outcome is unknown"
            ) from error
        except asyncio.CancelledError:
            await self._stop_process(process)
            # Docker may have committed the request before its CLI was stopped.
            raise
        decoded_out = stdout.decode("utf-8", errors="replace")
        decoded_err = self._redact(stderr.decode("utf-8", errors="replace"))
        if process.returncode != 0:
            error_type = AmbiguousDockerOperation if mutating else DockerCommandError
            qualifier = "may have taken effect" if mutating else "failed"
            message = (
                f"Docker command {qualifier} (exit {process.returncode}): "
                f"{decoded_err[-400:]}"
            )
            if error_type is DockerCommandError:
                error = DockerCommandError(
                    message,
                    exit_code=process.returncode,
                    sanitized_stderr=decoded_err[-400:],
                )
                self._write_error_evidence(error)
                raise error
            raise error_type(message)
        return decoded_out.strip()

    def _write_error_evidence(self, error: DockerCommandError) -> None:
        path = self.error_evidence_path
        if path is None:
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        payload = json.dumps(
            {
                "error_type": type(error).__name__,
                "exit_code": error.exit_code,
                "stderr": error.sanitized_stderr,
                "captured_at": time.time(),
            },
            sort_keys=True,
        ) + "\n"
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o600,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(payload)
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    async def _stop_process(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()

    def _redact(self, value: str) -> str:
        value = re.sub(
            r"mongodb(?:\+srv)?://[^\s'\"<>]+", "[MONGODB_URI_REDACTED]", value,
            flags=re.IGNORECASE,
        )
        for secret in self._secrets:
            value = value.replace(secret, "[SECRET_REDACTED]")
        return value


@dataclass(frozen=True)
class _Snapshot:
    containers: dict[str, dict]
    networks: dict[str, dict]
    mongo_ips: dict[str, str]
    volume: dict


class MongoNetworkIsolationAdapter:
    """Inspect and apply a single-project MongoDB network quarantine.

    Start with ``preflight``. Network transitions are one-way: errors never
    reconnect MongoDB to a writer/controller network. A separate, explicit
    successful-cycle operation may restore the initial topology; it requires
    an operator gate and a fresh adapter. A complete preflight is required
    after an ambiguous command.
    """

    def __init__(
        self, target: IsolationTarget, *, runner: CommandRunner | None = None
    ):
        self.target = target
        self.runner = runner or DockerCommandRunner()
        self._stage: str | None = None
        self._blocked = False
        self._mongo_ips: dict[str, str] = {}
        self._resource_ids: dict[str, str] = {}
        self._network_ids: dict[str, str] = {}
        self._volume_identity: tuple | None = None
        self._mongo_mount_identity: tuple | None = None
        self._window_identity: tuple | None = None

    INTERRUPTED_RECOVERY_CONFIRMATION = (
        "I_APPROVE_B52_A2_INTERRUPTED_RUN_RECOVERY"
    )

    def _compose(self, *args: str) -> list[str]:
        command = [
            "docker",
            "compose",
            "--project-directory",
            str(self.target.project_directory),
            "-p",
            self.target.project,
            "-f",
            str(self.target.compose_file),
        ]
        for profile in self.target.compose_profiles:
            command.extend(("--profile", profile))
        command.extend(args)
        return command

    async def _run(self, argv: Sequence[str], *, mutating: bool = False) -> str:
        return await self.runner.run(
            argv, timeout=float(self.target.operation_timeout_seconds), mutating=mutating
        )

    async def _mutate(self, argv: Sequence[str]) -> str:
        self._ensure_unblocked()
        try:
            return await self._run(argv, mutating=True)
        except BaseException:
            # No attempted inverse operation: a timed-out Docker CLI may have
            # changed effective networking before it was cancelled.
            self._blocked = True
            raise

    def _ensure_unblocked(self) -> None:
        if self._blocked:
            raise IsolationError(
                "adapter blocked after an ambiguous/failed mutation; require fresh preflight"
            )

    async def _service_container(self, service: str) -> dict:
        result = await self._run(self._compose("ps", "--all", "--quiet", service))
        ids = [line.strip() for line in result.splitlines() if line.strip()]
        if len(ids) != 1 or not _CONTAINER_ID.fullmatch(ids[0]):
            raise IsolationError(
                f"expected exactly one identified container for Compose service {service}"
            )
        inspected = json.loads(await self._run(("docker", "inspect", ids[0])))
        if not isinstance(inspected, list) or len(inspected) != 1:
            raise IsolationError(f"container inspection was not singular for {service}")
        container = inspected[0]
        labels = container.get("Config", {}).get("Labels") or {}
        if (
            labels.get("com.docker.compose.project") != self.target.project
            or labels.get("com.docker.compose.service") != service
        ):
            raise IsolationError(f"container ownership mismatch for service {service}")
        container["_lab_service"] = service
        return container

    async def _network(self, network: str) -> dict:
        name = f"{self.target.project}_{network}"
        inspected = json.loads(
            await self._run(("docker", "network", "inspect", name))
        )
        if not isinstance(inspected, list) or len(inspected) != 1:
            raise IsolationError(f"network inspection was not singular for {network}")
        result = inspected[0]
        labels = result.get("Labels") or {}
        if result.get("Name") != name or labels.get("com.docker.compose.project") != self.target.project:
            raise IsolationError(f"network ownership mismatch for {network}")
        return result

    async def _volume(self) -> dict:
        name = f"{self.target.project}_{self.target.mongo_volume}"
        inspected = json.loads(await self._run(("docker", "volume", "inspect", name)))
        if not isinstance(inspected, list) or len(inspected) != 1:
            raise IsolationError("MongoDB volume inspection was not singular")
        volume = inspected[0]
        labels = volume.get("Labels") or {}
        if (
            volume.get("Name") != name
            or labels.get("com.docker.compose.project") != self.target.project
            or labels.get("com.docker.compose.volume") != self.target.mongo_volume
        ):
            raise IsolationError("MongoDB volume ownership mismatch")
        return volume

    async def _snapshot(self) -> _Snapshot:
        service_names = (
            self.target.mongo_service,
            *self.target.writer_services,
            *self.target.external_services,
            self.target.controller_service,
            self.target.offline_service,
        )
        containers = {}
        for service in service_names:
            containers[service] = await self._service_container(service)
        network_names = (
            self.target.writer_network,
            self.target.controller_network,
            self.target.offline_network,
            self.target.external_network,
            *(
                network
                for allowed in self.target.writer_network_allowlist.values()
                for network in allowed
            ),
        )
        networks = {}
        for network in network_names:
            networks[network] = await self._network(network)
        mongo = containers[self.target.mongo_service]
        mongo_networks = mongo.get("NetworkSettings", {}).get("Networks") or {}
        mongo_ips = {}
        for network_name, network_state in mongo_networks.items():
            prefix = f"{self.target.project}_"
            if network_name.startswith(prefix):
                logical_name = network_name[len(prefix):]
                address = network_state.get("IPAddress")
                if address:
                    mongo_ips[logical_name] = address.split("/", 1)[0]
        return _Snapshot(containers, networks, mongo_ips, await self._volume())

    def _validate_snapshot(self, snapshot: _Snapshot, stage: str) -> None:
        if stage not in {"initial", "quarantine", "offline"}:
            raise ValueError(f"unknown network stage: {stage}")
        target = self.target
        mongo_name = target.mongo_service
        expected_mongo_networks = {
            "initial": {target.writer_network, target.controller_network},
            "quarantine": {target.controller_network},
            "offline": {target.offline_network},
        }[stage]
        mongo = snapshot.containers[mongo_name]
        if mongo.get("State", {}).get("Status") != "running":
            raise IsolationError("MongoDB target is not running")
        if mongo.get("HostConfig", {}).get("Privileged") is True:
            raise IsolationError("privileged MongoDB container is an alternate-route risk")
        network_mode = mongo.get("HostConfig", {}).get("NetworkMode", "")
        if network_mode == "host" or network_mode.startswith("container:"):
            raise IsolationError("MongoDB uses an alternate host/container network mode")
        if mongo.get("HostConfig", {}).get("Links"):
            raise IsolationError("MongoDB has legacy links outside the declared allowlist")
        actual_mongo_networks = set(
            mongo.get("NetworkSettings", {}).get("Networks") or {}
        )
        expected_docker_networks = {
            f"{target.project}_{name}" for name in expected_mongo_networks
        }
        if actual_mongo_networks != expected_docker_networks:
            raise IsolationError(
                f"MongoDB network allowlist mismatch at {stage}: "
                f"expected {sorted(expected_docker_networks)}, got {sorted(actual_mongo_networks)}"
            )
        port_bindings = mongo.get("NetworkSettings", {}).get("Ports") or {}
        if "27017/tcp" not in port_bindings:
            raise IsolationError("MongoDB endpoint does not expose the expected 27017/tcp port")
        if any(bindings for bindings in port_bindings.values()):
            raise IsolationError("MongoDB has a host-published port")

        expected_network_members = {
            target.writer_network: {
                *(
                    snapshot.containers[service]["Id"]
                    for service in target.writer_services
                    if snapshot.containers[service].get("State", {}).get("Status")
                    == "running"
                ),
                mongo["Id"] if stage == "initial" else None,
            },
            target.controller_network: {
                self._container_ids(snapshot, (target.controller_service,))[0],
                mongo["Id"] if stage in {"initial", "quarantine"} else None,
            },
            target.offline_network: {
                (
                    self._container_ids(snapshot, (target.offline_service,))[0]
                    if snapshot.containers[target.offline_service].get("State", {}).get("Status")
                    == "running"
                    else None
                ),
                mongo["Id"] if stage == "offline" else None,
            },
            target.external_network: set(
                self._container_ids(snapshot, target.external_services)
            ),
        }
        for name, expected in expected_network_members.items():
            expected.discard(None)
            network = snapshot.networks[name]
            attached = set((network.get("Containers") or {}).keys())
            if attached != expected:
                raise IsolationError(
                    f"unexpected or missing member on network {name}: "
                    f"expected {sorted(expected)}, got {sorted(attached)}"
                )
            if name == target.offline_network and network.get("Internal") is not True:
                raise IsolationError("offline network must be Docker-internal")
            if name == target.external_network and network.get("Internal") is not True:
                raise IsolationError("external simulation network must be Docker-internal")

        expected_attachments = {
            mongo_name: expected_docker_networks,
            **{
                # Inspect preserves configured network attachments after stop;
                # active endpoint membership is validated separately above.
                service: {
                    f"{target.project}_{network}"
                    for network in target.writer_network_allowlist[service]
                }
                for service in target.writer_services
            },
            **{
                service: {f"{target.project}_{target.external_network}"}
                for service in target.external_services
            },
            target.controller_service: {f"{target.project}_{target.controller_network}"},
            target.offline_service: {f"{target.project}_{target.offline_network}"},
        }
        for service, expected in expected_attachments.items():
            container = snapshot.containers[service]
            actual = set(container.get("NetworkSettings", {}).get("Networks") or {})
            if actual != expected:
                raise IsolationError(
                    f"service {service} has an unexpected network route: "
                    f"expected {sorted(expected)}, got {sorted(actual)}"
                )
            status = container.get("State", {}).get("Status")
            if service in target.writer_services and stage in {"quarantine", "offline"}:
                if status not in {"running", "exited"}:
                    raise IsolationError(f"writer {service} has ambiguous state {status!r}")
                if status != "running" and container.get("State", {}).get("Running") is True:
                    raise IsolationError(f"writer {service} state is inconsistent")
            elif service != target.offline_service and status != "running":
                raise IsolationError(f"required service {service} is not running")
            if service == target.offline_service and stage == "offline" and status != "running":
                raise IsolationError("offline probe service is not running")

        for service in target.writer_services:
            container = snapshot.containers[service]
            container_id = container["Id"]
            running = container.get("State", {}).get("Status") == "running"
            for network_name in target.writer_network_allowlist[service]:
                members = snapshot.networks[network_name].get("Containers") or {}
                if (container_id in members) is not running:
                    raise IsolationError(
                        f"writer {service} membership on allowed network {network_name} is inconsistent"
                    )

        db_mounts = [
            mount for mount in mongo.get("Mounts", [])
            if mount.get("Destination") == "/data/db"
        ]
        expected_volume_name = f"{target.project}_{target.mongo_volume}"
        if (
            len(db_mounts) != 1
            or db_mounts[0].get("Type") != "volume"
            or db_mounts[0].get("Name") != expected_volume_name
        ):
            raise IsolationError("MongoDB /data/db is not the uniquely identified target volume")
        auxiliary_mounts = set()
        for mount in mongo.get("Mounts", []):
            destination = mount.get("Destination")
            if destination == "/data/db":
                continue
            if destination in target.mongo_auxiliary_volume_mounts:
                if (
                    mount.get("Type") != "volume"
                    or not mount.get("Name")
                    or mount.get("Name") == expected_volume_name
                ):
                    raise IsolationError("MongoDB auxiliary volume mount identity is invalid")
                auxiliary_mounts.add(destination)
            elif mount.get("RW") is True:
                raise IsolationError("MongoDB has an unexpected writable mount")
        if auxiliary_mounts != set(target.mongo_auxiliary_volume_mounts):
            raise IsolationError("MongoDB auxiliary volume mount inventory is incomplete")
        if stage == "offline" and any(
            snapshot.containers[service].get("HostConfig", {})
            .get("RestartPolicy", {}).get("Name") != "no"
            for service in target.writer_services
        ):
            raise IsolationError("one or more writer restart policies are still enabled")

    @staticmethod
    def _container_ids(snapshot: _Snapshot, services: Sequence[str]) -> list[str]:
        return [snapshot.containers[service]["Id"] for service in services]

    def _stage_evidence(
        self, snapshot: _Snapshot, *, stage: str, operation: str, details: dict
    ) -> Evidence:
        self._validate_snapshot(snapshot, stage)
        return Evidence(operation, True, False, details)

    async def preflight(self) -> Evidence:
        self._ensure_unblocked()
        snapshot = await self._snapshot()
        self._validate_snapshot(snapshot, "initial")
        self._mongo_ips = dict(snapshot.mongo_ips)
        self._resource_ids = {
            service: container["Id"]
            for service, container in snapshot.containers.items()
        }
        self._network_ids = {
            name: network["Id"] for name, network in snapshot.networks.items()
        }
        self._volume_identity = self._volume_fingerprint(snapshot.volume)
        self._mongo_mount_identity = self._mongo_mount_fingerprint(snapshot)
        required = {self.target.writer_network, self.target.controller_network}
        if not required.issubset(self._mongo_ips):
            raise IsolationError("could not capture MongoDB's initial network IP addresses")
        self._stage = "initial"
        return Evidence(
            "preflight",
            True,
            False,
            {
                "writer_inventory_complete": True,
                "writers": {
                    service: snapshot.containers[service]["Id"]
                    for service in self.target.writer_services
                },
                "external_writers": {
                    service: snapshot.containers[service]["Id"]
                    for service in self.target.external_services
                },
                "mongo_ips": {
                    key: self._mongo_ips[key] for key in sorted(required)
                },
                "mongo_volume": f"{self.target.project}_{self.target.mongo_volume}",
            },
        )

    async def validate_preconditions(self, *, phase) -> Evidence:
        self._ensure_unblocked()
        phase_value = getattr(phase, "value", phase)
        stage_by_phase = {
            "preflight": ("initial",),
            # Controller validation runs immediately before each operation;
            # these phases therefore admit their verified pre- and post-states.
            "network_quarantined": ("initial", "quarantine"),
            "writers_drained": ("quarantine", "offline"),
            "mongo_recovered": ("offline",),
            "reconcile": ("offline",),
            "backup": ("offline",),
        }
        stages = stage_by_phase.get(phase_value)
        if stages is None:
            raise IsolationError(f"unsupported offline phase: {phase_value!r}")
        snapshot = await self._snapshot()
        failures = []
        validated_stage = None
        for stage in stages:
            try:
                self._validate_snapshot(snapshot, stage)
                if stage == "offline" and (
                    not self._mongo_ips
                    or self.target.offline_network not in self._mongo_ips
                ):
                    raise IsolationError("offline network IP evidence is unavailable")
                validated_stage = stage
                break
            except IsolationError as error:
                failures.append(error)
        if validated_stage is None:
            raise IsolationError(
                f"preconditions do not match phase {phase_value!r}"
            ) from failures[-1]
        if (
            validated_stage == "offline"
            and self._window_identity is not None
            and self._window_fingerprint(snapshot) != self._window_identity
        ):
            raise IsolationError("offline topology changed after MongoDB recovery")
        return Evidence(
            "validate_preconditions",
            True,
            False,
            {"preconditions_valid": True, "phase": str(phase_value)},
        )

    async def control_restarts(self) -> Evidence:
        self._ensure_unblocked()
        if self._stage not in {"initial", "quarantine"}:
            raise IsolationError("restart control requires a preflight or quarantined writer network")
        snapshot = await self._snapshot()
        self._validate_snapshot(snapshot, self._stage)
        policy: dict[str, str] = {}
        for service in self.target.writer_services:
            container = snapshot.containers[service]
            await self._mutate(
                ("docker", "update", "--restart=no", container["Id"])
            )
            verified = await self._inspect_container_id(container["Id"])
            policy[service] = (
                verified.get("HostConfig", {}).get("RestartPolicy", {}).get("Name", "")
            )
            if policy[service] != "no":
                self._blocked = True
                raise IsolationError(f"restart policy for writer {service} was not disabled")
        return Evidence(
            "control_restarts",
            True,
            False,
            {"writer_restarts_disabled": True, "effective_policies": policy},
        )

    async def _inspect_container_id(self, container_id: str) -> dict:
        result = json.loads(await self._run(("docker", "inspect", container_id)))
        if not isinstance(result, list) or len(result) != 1:
            raise IsolationError("container reinspection was not singular")
        return result[0]

    async def quarantine_network(self) -> Evidence:
        self._ensure_unblocked()
        if self._stage != "initial":
            raise IsolationError("network quarantine requires a successful initial preflight")
        before = await self._snapshot()
        self._validate_snapshot(before, "initial")
        mongo_id = before.containers[self.target.mongo_service]["Id"]
        await self._mutate(
            (
                "docker",
                "network",
                "disconnect",
                "-f",
                f"{self.target.project}_{self.target.writer_network}",
                mongo_id,
            )
        )
        after = await self._snapshot()
        self._validate_snapshot(after, "quarantine")
        self._mongo_ips[self.target.controller_network] = after.mongo_ips[
            self.target.controller_network
        ]
        probe_labels = await self._run_denial_probes(
            after,
            sources=(*self.target.writer_services, *self.target.external_services),
            hosts=(
                self._mongo_ips[self.target.writer_network],
                self._mongo_ips[self.target.controller_network],
            ),
            phase="quarantine",
        )
        await self._require_probe(
            self.target.controller_service,
            "ping",
            f"controller-allowlisted-{secrets.token_hex(8)}",
            expected="connected",
        )
        controller_ip = self._mongo_ips[self.target.controller_network]
        await self._require_probe(
            self.target.controller_service,
            "ping",
            f"controller-direct-allowlisted-{secrets.token_hex(8)}",
            expected="connected",
            host=controller_ip,
        )
        self._stage = "quarantine"
        return Evidence(
            "quarantine_network",
            True,
            False,
            {
                "all_writer_routes_blocked": True,
                "existing_sessions_blocked": True,
                "external_writers_enumerated": True,
                "denied_probes": probe_labels,
                "controller_allowed_by_hostname_and_ip": True,
                "effective_mongo_networks": sorted(
                    after.containers[self.target.mongo_service]["NetworkSettings"]["Networks"]
                ),
                "mongo_ips": dict(self._mongo_ips),
            },
        )

    async def transition_to_offline(self) -> Evidence:
        self._ensure_unblocked()
        if self._stage != "quarantine":
            raise IsolationError("offline transition requires verified writer quarantine")
        before = await self._snapshot()
        self._validate_snapshot(before, "quarantine")
        for service in self.target.writer_services:
            if (
                before.containers[service].get("HostConfig", {})
                .get("RestartPolicy", {}).get("Name") != "no"
            ):
                raise IsolationError("restart policies must be disabled before offline transition")
        mongo_id = before.containers[self.target.mongo_service]["Id"]
        await self._mutate(
            (
                "docker",
                "network",
                "disconnect",
                "-f",
                f"{self.target.project}_{self.target.controller_network}",
                mongo_id,
            )
        )
        await self._mutate(
            (
                "docker",
                "network",
                "connect",
                "--alias",
                self.target.mongo_service,
                f"{self.target.project}_{self.target.offline_network}",
                mongo_id,
            )
        )
        await self._mutate(
            self._compose("up", "-d", "--no-deps", self.target.offline_service)
        )
        after = await self._snapshot()
        self._validate_snapshot(after, "offline")
        self._mongo_ips[self.target.offline_network] = after.mongo_ips[
            self.target.offline_network
        ]
        self._stage = "offline"
        return Evidence(
            "transition_to_offline",
            True,
            False,
            {
                "effective_mongo_networks": sorted(
                    after.containers[self.target.mongo_service]["NetworkSettings"]["Networks"]
                ),
                "mongo_ips": dict(self._mongo_ips),
                "offline_network_internal": True,
                "controller_route_removed": True,
            },
        )

    async def drain_writers(self) -> Evidence:
        """Stop only the inventoried writer containers; policies remain disabled."""
        self._ensure_unblocked()
        if self._stage != "quarantine":
            raise IsolationError("writer drain requires verified network quarantine")
        before = await self._snapshot()
        self._validate_snapshot(before, "quarantine")
        for service in self.target.writer_services:
            container = before.containers[service]
            if container.get("State", {}).get("Status") == "running":
                await self._mutate(("docker", "stop", "--time", "10", container["Id"]))
        after = await self._snapshot()
        self._validate_snapshot(after, "quarantine")
        if any(after.containers[s].get("State", {}).get("Status") != "exited"
               for s in self.target.writer_services):
            raise IsolationError("not all inventoried writers drained")
        if any(after.containers[s].get("HostConfig", {}).get("RestartPolicy", {}).get("Name") != "no"
               for s in self.target.writer_services):
            raise IsolationError("writer restart policy changed during drain")
        # Only after every inventoried writer is stopped do we remove the
        # controller route and attach Mongo to the dedicated offline network.
        await self.transition_to_offline()
        return Evidence("drain_writers", True, False, {
            "writers_drained": True,
            "stopped_writer_ids": {s: after.containers[s]["Id"] for s in self.target.writer_services},
        })

    async def recover_mongo(self) -> Evidence:
        """Restart the identified Mongo container on its offline-only network."""
        self._ensure_unblocked()
        if self._stage == "quarantine":
            # Supports direct adapter use while preserving the controller's
            # required drain-before-offline sequencing.
            raise IsolationError("Mongo recovery requires completed writer drain")
        if self._stage != "offline":
            raise IsolationError("Mongo recovery requires offline-only networking")
        before = await self._snapshot()
        self._validate_snapshot(before, "offline")
        if any(
            before.containers[service].get("State", {}).get("Status") != "exited"
            or before.containers[service].get("HostConfig", {})
            .get("RestartPolicy", {}).get("Name") != "no"
            for service in self.target.writer_services
        ):
            raise IsolationError(
                "MongoDB recovery requires every writer stopped with restart disabled"
            )
        mongo_id = before.containers[self.target.mongo_service]["Id"]
        volume_name = f"{self.target.project}_{self.target.mongo_volume}"
        if before.volume.get("Name") != volume_name:
            raise IsolationError("Mongo recovery volume identity changed")
        await self._mutate(("docker", "stop", "--time", "10", mongo_id))
        stopped = await self._inspect_container_id(mongo_id)
        if stopped.get("State", {}).get("Status") != "exited":
            raise IsolationError("MongoDB did not stop cleanly")
        await self._mutate(("docker", "start", mongo_id))
        after = await self._snapshot()
        self._validate_snapshot(after, "offline")
        if after.containers[self.target.mongo_service]["Id"] != mongo_id:
            raise IsolationError("MongoDB container identity changed during recovery")
        mounts = [m for m in after.containers[self.target.mongo_service].get("Mounts", [])
                  if m.get("Destination") == "/data/db"]
        if len(mounts) != 1 or mounts[0].get("Name") != volume_name or after.volume.get("Name") != volume_name:
            raise IsolationError("MongoDB recovery did not preserve the identified volume")
        if any(after.containers[s].get("State", {}).get("Status") != "exited"
               for s in self.target.writer_services):
            raise IsolationError("writer appeared during MongoDB recovery")
        ready = False
        last_probe_failure: ProbeFailure | None = None
        deadline = time.monotonic() + self.target.operation_timeout_seconds
        while time.monotonic() < deadline:
            current = await self._snapshot()
            self._validate_snapshot(current, "offline")
            if current.containers[self.target.mongo_service]["Id"] != mongo_id:
                raise IsolationError("MongoDB identity changed while recovering journal")
            try:
                await self._require_probe(
                    self.target.offline_service, "ping",
                    f"recovery-ready-{secrets.token_hex(8)}", expected="connected",
                )
                ready = True
                after = current
                break
            except ProbeFailure as error:
                last_probe_failure = error
                await asyncio.sleep(min(0.25, max(0, deadline - time.monotonic())))
        if not ready:
            if last_probe_failure is None:
                diagnostic = "last_probe_category=not_observed"
            else:
                diagnostic = (
                    f"last_probe_category={last_probe_failure.category}"
                )
                if last_probe_failure.error_type:
                    diagnostic += (
                        "; last_probe_error_type="
                        f"{last_probe_failure.error_type}"
                    )
            _LOGGER.error(
                "MongoDB startup recovery deadline exceeded; %s", diagnostic
            )
            raise IsolationError(
                "MongoDB did not complete startup recovery before deadline; "
                f"{diagnostic}"
            )
        # Docker may reassign the endpoint IP on restart. From this point on the
        # post-recovery address, not the pre-restart observation, is the pin.
        self._mongo_ips.update(after.mongo_ips)
        self._window_identity = self._window_fingerprint(after)
        return Evidence("recover_mongo", True, False, {
            "journal_recovered": True, "same_volume": True, "writers_absent": True,
            "mongo_container_id": mongo_id, "mongo_volume": volume_name,
            "offline_network_only": True,
            "mongo_ip_after_restart": self._mongo_ips[self.target.offline_network],
        })

    async def inspect_interrupted_topology(self, *, expected: dict) -> Evidence:
        """Read-only gate for a stale A2 run before explicit topology recovery."""
        self._ensure_unblocked()
        if self._stage is not None:
            raise IsolationError("interrupted topology inspection requires a fresh adapter")
        snapshot = await self._snapshot()
        self._validate_snapshot(snapshot, "offline")
        self._validate_interrupted_resource_identity(snapshot, expected)
        mongo = snapshot.containers[self.target.mongo_service]
        health = mongo.get("State", {}).get("Health", {}).get("Status")
        if health != "healthy":
            raise IsolationError("MongoDB must be healthy before interrupted recovery")
        self._mongo_ips = dict(snapshot.mongo_ips)
        self._resource_ids = {
            service: container["Id"]
            for service, container in snapshot.containers.items()
        }
        self._network_ids = {
            name: network["Id"] for name, network in snapshot.networks.items()
        }
        self._volume_identity = self._volume_fingerprint(snapshot.volume)
        self._mongo_mount_identity = self._mongo_mount_fingerprint(snapshot)
        return Evidence(
            "inspect_interrupted_topology",
            True,
            False,
            self._interrupted_topology_details(snapshot, None, health),
        )

    async def restore_interrupted_topology(
        self,
        *,
        operator_confirmation: str,
        expected: dict,
    ) -> Evidence:
        """Restore only an explicitly reviewed, exact offline-only A2 state."""
        if operator_confirmation != self.INTERRUPTED_RECOVERY_CONFIRMATION:
            raise IsolationError("explicit interrupted-run recovery confirmation required")
        self._ensure_unblocked()
        if self._stage is not None:
            raise IsolationError("interrupted recovery requires a fresh adapter")
        await self.inspect_interrupted_topology(expected=expected)
        return await self._restore_initial_topology(expected=expected)

    async def validate_window(
        self, *, operation: str, candidate_id: str | None = None
    ) -> Evidence:
        """Revalidate the live offline topology before authorizing each action."""
        self._ensure_unblocked()
        allowed_operations = {
            "open", "assert_active", "acquire_upload_ownership", "finalize_upload",
            "delete_partial", "delete_completed_original",
            "confirm_original_cleanup",
        }
        if operation not in allowed_operations:
            raise IsolationError("offline window operation is not allowlisted")
        if operation != "open" and (
            not isinstance(candidate_id, str) or not candidate_id
        ) and operation not in {"assert_active"}:
            raise IsolationError("offline window candidate identity is missing")
        if self._stage != "offline" or self._window_identity is None:
            raise IsolationError("offline recovery has not established a window baseline")
        snapshot = await self._snapshot()
        self._validate_snapshot(snapshot, "offline")
        if self._window_fingerprint(snapshot) != self._window_identity:
            raise IsolationError("offline resource identity or topology changed")
        if self._mongo_ips.get(self.target.offline_network) != snapshot.mongo_ips.get(
            self.target.offline_network
        ):
            raise IsolationError("MongoDB offline IP changed after recovery")
        mongo_endpoint = self._mongo_endpoint(snapshot)
        return Evidence(
            "validate_window", True, False, {
                "operation": operation,
                "candidate_id": candidate_id,
                "window_valid": True,
                "resource_identities_valid": True,
                "topology_valid": True,
                "mongo_ip_current": True,
                "mongo_endpoint": mongo_endpoint,
                "writers_absent": True,
                "restart_policies_disabled": True,
            }
        )

    async def restore_initial_topology(
        self, *, operator_confirmation: str
    ) -> Evidence:
        """Restore the initial topology only after an external journal gate.

        This is intentionally not an error-recovery path. The caller must
        independently verify that the prior offline window closed cleanly,
        that its durable journal is unambiguous, and that its operator lock is
        released before supplying the confirmation.
        """
        confirmation = "I_VERIFIED_A2_COMPLETED_WITH_CLOSED_WINDOW_AND_CLEAN_JOURNAL"
        if operator_confirmation != confirmation:
            raise IsolationError("explicit successful-cycle confirmation required")
        self._ensure_unblocked()
        if self._stage is not None:
            raise IsolationError("topology restoration requires a fresh adapter")
        return await self._restore_initial_topology(expected=None)

    async def _restore_initial_topology(self, *, expected: dict | None) -> Evidence:
        self._ensure_unblocked()
        if self._stage is not None:
            raise IsolationError("topology restoration requires a fresh adapter")
        before = await self._snapshot()
        self._validate_snapshot(before, "offline")
        if expected is not None:
            self._validate_interrupted_resource_identity(before, expected)
        for service in self.target.writer_services:
            writer = before.containers[service]
            if (
                writer.get("State", {}).get("Status") != "exited"
                or writer.get("HostConfig", {}).get("RestartPolicy", {}).get("Name")
                != "no"
            ):
                raise IsolationError(
                    "topology restoration requires every writer stopped with restart disabled"
                )
        mongo_id = before.containers[self.target.mongo_service]["Id"]
        volume_identity = self._volume_fingerprint(before.volume)
        mount_identity = self._mongo_mount_fingerprint(before)
        resource_ids = {
            service: container["Id"]
            for service, container in before.containers.items()
        }
        network_ids = {
            name: network["Id"] for name, network in before.networks.items()
        }

        # Add the allowlisted routes while writers are still stopped, then
        # remove the offline-only route before allowing writers to start.
        try:
            await self._mutate(
                (
                    "docker",
                    "network",
                    "connect",
                    "--alias",
                    self.target.mongo_service,
                    f"{self.target.project}_{self.target.writer_network}",
                    mongo_id,
                )
            )
            await self._mutate(
                (
                    "docker",
                    "network",
                    "connect",
                    "--alias",
                    self.target.mongo_service,
                    f"{self.target.project}_{self.target.controller_network}",
                    mongo_id,
                )
            )
            await self._mutate(
                (
                    "docker",
                    "network",
                    "disconnect",
                    "-f",
                    f"{self.target.project}_{self.target.offline_network}",
                    mongo_id,
                )
            )
            for service in self.target.writer_services:
                await self._mutate(
                    (
                        "docker",
                        "update",
                        "--restart=unless-stopped",
                        resource_ids[service],
                    )
                )
            for service in self.target.writer_services:
                await self._mutate(("docker", "start", resource_ids[service]))

            after = await self._snapshot()
            self._validate_snapshot(after, "initial")
            if (
                {
                    service: container["Id"]
                    for service, container in after.containers.items()
                }
                != resource_ids
                or {name: network["Id"] for name, network in after.networks.items()}
                != network_ids
                or self._volume_fingerprint(after.volume) != volume_identity
                or self._mongo_mount_fingerprint(after) != mount_identity
            ):
                raise IsolationError(
                    "resource identity changed while restoring the initial topology"
                )
            restart_policies = {
                service: after.containers[service]
                .get("HostConfig", {})
                .get("RestartPolicy", {})
                .get("Name")
                for service in self.target.writer_services
            }
            if any(policy != "unless-stopped" for policy in restart_policies.values()):
                raise IsolationError("writer restart policies were not restored")
            pings = {}
            for service in (self.target.controller_service, *self.target.writer_services):
                await self._require_probe(
                    service,
                    "ping",
                    f"topology-restored-{secrets.token_hex(8)}",
                    expected="connected",
                )
                pings[service] = "connected"
        except BaseException:
            # A partial explicit restoration is not rolled back automatically.
            self._blocked = True
            raise

        self._mongo_ips = dict(after.mongo_ips)
        self._resource_ids = resource_ids
        self._network_ids = network_ids
        self._volume_identity = volume_identity
        self._mongo_mount_identity = mount_identity
        self._stage = "initial"
        return Evidence(
            (
                "restore_interrupted_topology"
                if expected is not None
                else "restore_initial_topology"
            ),
            True,
            False,
            {
                "initial_topology_verified": True,
                "same_resources": True,
                "same_volume": True,
                "writer_restart_policies_restored": True,
                "writer_connectivity_verified": True,
                **(
                    self._interrupted_topology_details(after, pings, "healthy")
                    if expected is not None
                    else {}
                ),
            },
        )

    def _validate_interrupted_resource_identity(
        self, snapshot: _Snapshot, expected: dict
    ) -> None:
        mongo = snapshot.containers[self.target.mongo_service]
        if mongo.get("Id") != expected.get("mongo_container_id"):
            raise IsolationError("interrupted recovery MongoDB container identity changed")
        expected_writers = expected.get("writer_container_ids")
        if not isinstance(expected_writers, dict) or any(
            snapshot.containers[service].get("Id") != expected_writers.get(service)
            for service in self.target.writer_services
        ):
            raise IsolationError("interrupted recovery writer container identity changed")
        expected_networks = expected.get("network_ids")
        if not isinstance(expected_networks, dict) or any(
            snapshot.networks[name].get("Id") != expected_networks.get(name)
            for name in (
                self.target.writer_network,
                self.target.controller_network,
                self.target.offline_network,
                self.target.external_network,
            )
        ):
            raise IsolationError("interrupted recovery network identity changed")
        mounts = {
            item.get("Destination"): item.get("Name")
            for item in snapshot.containers[self.target.mongo_service].get("Mounts", [])
            if isinstance(item, dict)
        }
        if mounts.get("/data/db") != expected.get("mongo_data_volume"):
            raise IsolationError("interrupted recovery MongoDB data volume changed")
        if mounts.get("/data/configdb") != expected.get("mongo_configdb_volume"):
            raise IsolationError("interrupted recovery MongoDB config volume changed")

    def _interrupted_topology_details(
        self, snapshot: _Snapshot, probe, health: str
    ) -> dict:
        mongo = snapshot.containers[self.target.mongo_service]
        details = {
            "mongo_container_id": mongo["Id"],
            "mongo_state": mongo.get("State", {}).get("Status"),
            "mongo_health": health,
            "mongo_restart_policy": (
                mongo.get("HostConfig", {}).get("RestartPolicy", {}).get("Name")
            ),
            "mongo_networks": sorted(
                name.removeprefix(f"{self.target.project}_")
                for name in (mongo.get("NetworkSettings", {}).get("Networks") or {})
            ),
            "network_ids": {
                name: snapshot.networks[name]["Id"]
                for name in (
                    self.target.writer_network,
                    self.target.controller_network,
                    self.target.offline_network,
                    self.target.external_network,
                )
            },
            "mongo_mounts": {
                item.get("Destination"): item.get("Name")
                for item in mongo.get("Mounts", [])
                if isinstance(item, dict)
                and item.get("Destination") in {"/data/db", "/data/configdb"}
            },
            "writer_container_ids": {
                service: snapshot.containers[service]["Id"]
                for service in self.target.writer_services
            },
            "writer_states": {
                service: snapshot.containers[service].get("State", {}).get("Status")
                for service in self.target.writer_services
            },
            "writer_restart_policies": {
                service: snapshot.containers[service]
                .get("HostConfig", {})
                .get("RestartPolicy", {})
                .get("Name")
                for service in self.target.writer_services
            },
            "offline_ping": (
                "not_probed"
                if probe is None
                else (
                    "connected"
                    if isinstance(probe, dict)
                    and probe.get("ok") is True
                    and probe.get("kind") == "connected"
                    else "not_connected"
                )
            ),
        }
        if isinstance(probe, dict) and probe and all(
            value == "connected" for value in probe.values()
        ):
            details["pings"] = dict(probe)
        return details

    def _mongo_endpoint(self, snapshot: _Snapshot) -> dict[str, object]:
        """Return public endpoint metadata bound to the verified offline snapshot."""
        target = self.target
        mongo = snapshot.containers[target.mongo_service]
        container_id = mongo.get("Id")
        if (
            not isinstance(container_id, str)
            or not _CONTAINER_ID.fullmatch(container_id)
            or self._resource_ids.get(target.mongo_service) != container_id
        ):
            raise IsolationError("MongoDB endpoint container identity is unverified")

        network_name = f"{target.project}_{target.offline_network}"
        network = snapshot.networks[target.offline_network]
        network_id = network.get("Id")
        if (
            network.get("Name") != network_name
            or not isinstance(network_id, str)
            or self._network_ids.get(target.offline_network) != network_id
        ):
            raise IsolationError("MongoDB endpoint offline network identity is unverified")

        mongo_network = (
            mongo.get("NetworkSettings", {}).get("Networks", {}).get(network_name)
        )
        address = mongo_network.get("IPAddress") if isinstance(mongo_network, dict) else None
        try:
            host = str(ipaddress.ip_address(address))
        except (TypeError, ValueError) as error:
            raise IsolationError("MongoDB endpoint offline IP is invalid") from error
        if (
            host != snapshot.mongo_ips.get(target.offline_network)
            or host != self._mongo_ips.get(target.offline_network)
        ):
            raise IsolationError("MongoDB endpoint IP is not bound to the verified offline address")

        ports = mongo.get("NetworkSettings", {}).get("Ports")
        if (
            not isinstance(ports, dict)
            or "27017/tcp" not in ports
            or ports["27017/tcp"] not in (None, [])
        ):
            raise IsolationError("MongoDB endpoint 27017/tcp is missing or host-published")

        volume = snapshot.volume
        volume_name = f"{target.project}_{target.mongo_volume}"
        if (
            volume.get("Name") != volume_name
            or self._volume_identity is None
            or self._volume_fingerprint(volume) != self._volume_identity
            or not isinstance(volume.get("Driver"), str)
            or not isinstance(volume.get("Scope"), str)
        ):
            raise IsolationError("MongoDB endpoint volume identity is unverified")

        return {
            "host": host,
            "port": 27017,
            "container_id": container_id,
            "project": target.project,
            "network": target.offline_network,
            "network_name": network_name,
            "network_id": network_id,
            "volume": volume_name,
            "volume_driver": volume["Driver"],
            "volume_scope": volume["Scope"],
        }

    @staticmethod
    def _volume_fingerprint(volume: dict) -> tuple:
        labels = volume.get("Labels") or {}
        return (
            volume.get("Name"),
            volume.get("Driver"),
            volume.get("Scope"),
            tuple(sorted(labels.items())),
        )

    def _mongo_mount_fingerprint(self, snapshot: _Snapshot) -> tuple:
        mounts = snapshot.containers[self.target.mongo_service].get("Mounts") or []
        return tuple(
            sorted(
                (
                    mount.get("Type"),
                    mount.get("Name"),
                    mount.get("Destination"),
                    mount.get("RW"),
                )
                for mount in mounts
                if isinstance(mount, dict)
            )
        )

    def _window_fingerprint(self, snapshot: _Snapshot) -> tuple:
        if (
            not self._resource_ids
            or not self._network_ids
            or self._volume_identity is None
        ):
            raise IsolationError("preflight resource identities are unavailable")
        if any(
            snapshot.containers[service].get("Id") != expected
            for service, expected in self._resource_ids.items()
        ):
            raise IsolationError("container identity changed after preflight")
        if any(
            snapshot.networks[name].get("Id") != expected
            for name, expected in self._network_ids.items()
        ):
            raise IsolationError("network identity changed after preflight")
        if self._volume_fingerprint(snapshot.volume) != self._volume_identity:
            raise IsolationError("MongoDB volume identity changed after preflight")
        if self._mongo_mount_fingerprint(snapshot) != self._mongo_mount_identity:
            raise IsolationError("MongoDB mount identity changed after preflight")
        containers = tuple(
            (
                service,
                container["Id"],
                container.get("State", {}).get("Status"),
                tuple(sorted(
                    (
                        network_name,
                        state.get("IPAddress", ""),
                        state.get("GlobalIPv6Address", ""),
                    )
                    for network_name, state in (
                        container.get("NetworkSettings", {}).get("Networks") or {}
                    ).items()
                )),
            )
            for service, container in sorted(snapshot.containers.items())
        )
        networks = tuple(
            (
                name,
                snapshot.networks[name]["Id"],
                tuple(sorted((snapshot.networks[name].get("Containers") or {}).keys())),
            )
            for name in sorted(snapshot.networks)
        )
        return (
            tuple(sorted(self._resource_ids.items())),
            tuple(sorted(self._network_ids.items())),
            self._volume_fingerprint(snapshot.volume),
            containers,
            networks,
            tuple(sorted(snapshot.mongo_ips.items())),
        )

    async def wait_mongo_ready(self) -> Evidence:
        self._ensure_unblocked()
        if self._stage != "offline":
            raise IsolationError("Mongo readiness requires offline-only networking")
        deadline = time.monotonic() + self.target.operation_timeout_seconds
        last_error = None
        while time.monotonic() < deadline:
            snapshot = await self._snapshot()
            self._validate_snapshot(snapshot, "offline")
            if snapshot.mongo_ips.get(self.target.offline_network) != self._mongo_ips.get(
                self.target.offline_network
            ):
                raise IsolationError("MongoDB offline IP changed while waiting for readiness")
            try:
                await self._require_probe(
                    self.target.offline_service, "ping",
                    f"mongo-ready-{secrets.token_hex(8)}", expected="connected",
                )
                return Evidence("wait_mongo_ready", True, False, {
                    "mongo_ready": True, "mongo_container_id": snapshot.containers[self.target.mongo_service]["Id"],
                })
            except IsolationError as error:
                last_error = error
                await asyncio.sleep(min(0.25, max(0, deadline - time.monotonic())))
        raise IsolationError("MongoDB did not become ready before the operation deadline") from last_error

    async def probe_offline_allowed(self) -> Evidence:
        self._ensure_unblocked()
        if self._stage != "offline":
            raise IsolationError("offline probe requires the exclusive offline network stage")
        validated_before = await self.validate_window(operation="assert_active")
        verified_endpoint = validated_before.details["mongo_endpoint"]
        snapshot = await self._snapshot()
        self._validate_snapshot(snapshot, "offline")
        if (
            self._window_fingerprint(snapshot) != self._window_identity
            or self._mongo_ips.get(self.target.offline_network)
            != snapshot.mongo_ips.get(self.target.offline_network)
        ):
            raise IsolationError("MongoDB endpoint topology or IP changed before probing")
        offline_endpoint = self._mongo_endpoint(snapshot)
        if offline_endpoint != verified_endpoint:
            raise IsolationError("MongoDB endpoint identity changed before probing")
        offline_ip = offline_endpoint["host"]
        hostname = await self._require_probe(
            self.target.offline_service,
            "ping",
            f"offline-host-{secrets.token_hex(8)}",
            expected="connected",
        )
        direct = await self._require_probe(
            self.target.offline_service,
            "ping",
            f"offline-ip-{secrets.token_hex(8)}",
            expected="connected",
            host=offline_ip,
        )
        validated_after = await self.validate_window(operation="assert_active")
        if validated_after.details["mongo_endpoint"] != offline_endpoint:
            raise IsolationError("MongoDB endpoint identity changed during connectivity probes")
        return Evidence(
            "probe_offline_allowed",
            True,
            False,
            {
                "connection_allowed": True,
                "hostname_probe": hostname,
                "direct_ip_probe": direct,
                "mongo_ip": offline_ip,
                "mongo_endpoint": offline_endpoint,
            },
        )

    async def probe_writer_denied(self) -> Evidence:
        self._ensure_unblocked()
        if self._stage != "offline":
            raise IsolationError("final writer-denial probes require offline-only networking")
        snapshot = await self._snapshot()
        self._validate_snapshot(snapshot, "offline")
        hosts = tuple(
            self._mongo_ips[network]
            for network in (
                self.target.writer_network,
                self.target.controller_network,
                self.target.offline_network,
            )
            if network in self._mongo_ips
        )
        # Stopped writers have no Docker network endpoint and cannot be probed
        # with exec. Keep probing the independent external and controller
        # identities; the snapshot validator verifies the writers' endpoint
        # absence against the strict inventory.
        sources = (
            *(
                service for service in self.target.writer_services
                if snapshot.containers[service].get("State", {}).get("Status")
                == "running"
            ),
            *self.target.external_services,
            self.target.controller_service,
        )
        probes = await self._run_denial_probes(
            snapshot, sources=sources, hosts=hosts, phase="offline"
        )
        return Evidence(
            "probe_writer_denied",
            True,
            False,
            {
                "connection_denied": True,
                "all_writer_routes_blocked": True,
                "existing_sessions_blocked": True,
                "external_writers_enumerated": True,
                "controller_denied_during_offline": True,
                "stopped_writer_endpoints_absent": all(
                    snapshot.containers[service].get("State", {}).get("Status")
                    == "exited"
                    and snapshot.containers[service]["Id"]
                    not in (snapshot.networks[self.target.writer_network].get("Containers") or {})
                    for service in self.target.writer_services
                ),
                "denied_probes": probes,
                "tested_mongo_ips": list(hosts),
            },
        )

    async def _run_denial_probes(
        self,
        snapshot: _Snapshot,
        *,
        sources: Sequence[str],
        hosts: Sequence[str],
        phase: str,
    ) -> list[dict]:
        labels: list[dict] = []
        for source in sources:
            source_state = snapshot.containers[source].get("State", {}).get("Status")
            if source_state != "running":
                if source in self.target.writer_services and source_state == "exited":
                    # No exec against stopped writers; endpoint absence is
                    # verified from the effective container/network snapshots.
                    continue
                raise IsolationError(
                    f"cannot probe non-running source {source} (state={source_state!r})"
                )
            if source in self.target.persistent_probe_services:
                label = f"{phase}-{source}-persistent-{secrets.token_hex(8)}"
                await self._require_probe(
                    source, "ping", label, expected="connectivity_denied", persistent=True
                )
                labels.append({"source": source, "kind": "persistent", "label": label})
            label = f"{phase}-{source}-hostname-{secrets.token_hex(8)}"
            await self._require_probe(
                source, "ping", label, expected="connectivity_denied"
            )
            labels.append({"source": source, "kind": "hostname", "label": label})
            for address in hosts:
                label = f"{phase}-{source}-ip-{secrets.token_hex(8)}"
                await self._require_probe(
                    source,
                    "ping",
                    label,
                    expected="connectivity_denied",
                    host=address,
                )
                labels.append(
                    {"source": source, "kind": "direct_ip", "label": label, "target_ip": address}
                )
        return labels

    async def _require_probe(
        self,
        service: str,
        operation: str,
        label: str,
        *,
        expected: str,
        host: str | None = None,
        persistent: bool = False,
    ) -> dict:
        exec_args = ["exec", "-T"]
        runner_env = getattr(self.runner, "env", {})
        if persistent:
            args = [*self.target.probe_command, "ctl", operation, label]
        else:
            args = [
                *self.target.probe_command,
                "once",
                operation,
                label,
            ]
            if host is not None:
                args.append(host)
        if service == self.target.offline_service:
            if (
                not isinstance(runner_env, Mapping)
                or not isinstance(runner_env.get("MONGO_URI"), str)
                or not runner_env["MONGO_URI"]
            ):
                raise ProbeFailure(
                    "authentication", error_type="ConfigurationError"
                )
            container_id = self._resource_ids.get(service)
            if not isinstance(container_id, str) or not _CONTAINER_ID.fullmatch(
                container_id
            ):
                raise IsolationError(
                    "offline probe requires a preflight-bound container identity"
                )
            # Docker CLI supports importing a named host variable for `exec`;
            # Compose's exec --env NAME instead removed it from the child env.
            # The URI stays in the runner environment, never in argv.
            argv = [
                "docker",
                "exec",
                "--env",
                "MONGO_URI",
                container_id,
                *args,
            ]
        else:
            argv = self._compose(*exec_args, service, *args)
        try:
            output = await self._run(argv)
        except (IsolationError, OSError, asyncio.TimeoutError) as error:
            error_type = type(error).__name__
            if error_type not in _SAFE_PROBE_ERROR_TYPES:
                error_type = "DockerCommandError"
            raise ProbeFailure("execution", error_type=error_type) from None
        try:
            result = json.loads(output)
        except (json.JSONDecodeError, TypeError):
            raise ProbeFailure("invalid_response") from None
        if not isinstance(result, dict) or type(result.get("ok")) is not bool:
            raise ProbeFailure(
                "invalid_response",
                summary="probe result has no strict boolean status",
            ) from None
        if expected == "connected":
            if result.get("ok") is not True or result.get("kind") not in {
                "connected",
                "written",
            }:
                kind = result.get("kind")
                error_type = result.get("error")
                if (
                    kind == "connectivity_denied"
                    and error_type in _CONNECTIVITY_ERRORS
                ):
                    raise ProbeFailure(
                        "connectivity", error_type=error_type
                    ) from None
                if (
                    kind == "unexpected_mongo_error"
                    and error_type in _AUTHENTICATION_ERRORS
                ):
                    raise ProbeFailure(
                        "authentication", error_type=error_type
                    ) from None
                raise ProbeFailure(
                    "invalid_response",
                    summary="positive probe returned an unrecognized result",
                ) from None
        elif expected == "connectivity_denied":
            if (
                result.get("ok") is not False
                or result.get("kind") != "connectivity_denied"
                or result.get("error") not in _CONNECTIVITY_ERRORS
            ):
                raise ProbeFailure(
                    "invalid_response",
                    summary="negative probe was not a recognized connectivity denial",
                ) from None
        else:
            raise ValueError(f"unknown expected probe outcome: {expected}")
        return {"ok": result["ok"], "kind": result["kind"], "error": result.get("error")}

    async def inspect_connections(self) -> Evidence:
        self._ensure_unblocked()
        if self._stage != "offline":
            raise IsolationError("connection census requires offline-only networking")
        runner_env = getattr(self.runner, "env", {})
        inspector_uri = (
            runner_env.get("STAGE6_INSPECTOR_URI")
            if isinstance(runner_env, Mapping)
            else None
        )
        try:
            parsed_uri = urlsplit(inspector_uri) if isinstance(inspector_uri, str) else None
            auth_source = (
                parse_qs(parsed_uri.query).get("authSource", [None])[0]
                if parsed_uri is not None
                else None
            )
        except ValueError:
            parsed_uri = None
            auth_source = None
        if (
            parsed_uri is None
            or parsed_uri.scheme != "mongodb"
            or parsed_uri.hostname != "mongo"
            or parsed_uri.port != 27017
            or parsed_uri.username != "pdf_mongo_inspector"
            or not parsed_uri.password
            or parsed_uri.path != "/admin"
            or auth_source != "admin"
        ):
            raise IsolationError("connection census requires the configured inspector identity")
        snapshot = await self._snapshot()
        self._validate_snapshot(snapshot, "offline")
        container_id = self._resource_ids.get(self.target.offline_service)
        if not isinstance(container_id, str) or not _CONTAINER_ID.fullmatch(container_id):
            raise IsolationError(
                "connection census requires a preflight-bound offline container identity"
            )
        result = json.loads(
            await self._run(
                (
                    "docker",
                    "exec",
                    "--env",
                    "MONGO_URI",
                    container_id,
                    *self.target.probe_command,
                    "once",
                    "census",
                    f"census-{secrets.token_hex(8)}",
                )
            )
        )
        if (
            not isinstance(result, dict)
            or result.get("ok") is not True
            or result.get("kind") != "census"
            or result.get("scope") != "active_operations_only"
            or not isinstance(result.get("clients"), list)
            or any(not isinstance(value, str) for value in result["clients"])
        ):
            raise IsolationError("MongoDB connection census returned invalid evidence")
        offline_container_ip = self._service_ip(
            snapshot, self.target.offline_service, self.target.offline_network
        )
        allowed = {offline_container_ip, "127.0.0.1", "::1"}
        client_ips = self._validate_census_clients(result["clients"], allowed)
        return Evidence(
            "inspect_connections",
            True,
            False,
            {
                "unexpected_connections": False,
                "census_scope": "active_operations_only",
                "client_addresses": client_ips,
                "allowed_client_addresses": sorted(allowed),
            },
        )

    @classmethod
    def _validate_census_clients(
        cls, clients: Sequence[str], allowed: set[str]
    ) -> list[str]:
        """Normalize the census and reject every client outside the allowlist."""
        client_ips = sorted({cls._client_ip(value) for value in clients})
        unexpected = sorted(set(client_ips) - allowed)
        if unexpected:
            raise IsolationError(
                "MongoDB connection census found non-allowlisted client IPs; "
                f"observed={client_ips}, allowed={sorted(allowed)}, "
                f"unexpected={unexpected}"
            )
        return client_ips

    @staticmethod
    def _client_ip(value: str) -> str:
        candidate = value.strip()
        if candidate.startswith("[") and "]" in candidate:
            candidate = candidate[1:candidate.index("]")]
        elif candidate.count(":") == 1:
            candidate = candidate.rsplit(":", 1)[0]
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError as error:
            raise IsolationError("connection census contained an invalid client address") from error

    @staticmethod
    def _service_ip(snapshot: _Snapshot, service: str, network: str) -> str:
        state = snapshot.containers[service].get("NetworkSettings", {}).get("Networks", {})
        address = state.get(next(
            (name for name in state if name.endswith(f"_{network}")), ""
        ), {}).get("IPAddress")
        if not address:
            raise IsolationError(f"service {service} has no IP on {network}")
        return address.split("/", 1)[0]


def build_mongo_network_isolation_adapter(
    config: Mapping[str, object],
    *,
    compose_inventory: Mapping[str, object],
    runner: CommandRunner,
) -> MongoNetworkIsolationAdapter:
    """Construct the configured infrastructure adapter without operating Docker."""
    target = build_isolation_target(config, compose_inventory=compose_inventory)
    return MongoNetworkIsolationAdapter(target, runner=runner)
