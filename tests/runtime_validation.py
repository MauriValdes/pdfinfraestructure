"""Validación runtime de solo lectura para el Compose HTTP TEST."""

from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import subprocess
from typing import Callable, Mapping, Sequence
from urllib.parse import urlsplit

from tests.http_test_config import (
    EXPECTED_BASE_URL,
    EXPECTED_COMPOSE_PROJECT,
    EXPECTED_DATABASE,
    EXPECTED_COMPOSE_FILE,
    HttpTestConfig,
)


COMMAND_TIMEOUT_SECONDS = 8.0
MONGO_COMMAND_TIMEOUT_SECONDS = 14.0
EXPECTED_SERVICES = frozenset({"db", "crud-service", "gateway-service"})


class RuntimeValidationError(RuntimeError):
    """Discrepancia runtime con diagnóstico genérico y seguro."""

    def __init__(self, message: str, *, diagnostic: str | None = None) -> None:
        # `diagnostic` se acepta para que las pruebas demuestren el filtrado;
        # nunca se conserva ni se añade al mensaje público.
        del diagnostic
        super().__init__(message)


@dataclass(frozen=True)
class MountSnapshot:
    mount_type: str
    name: str
    destination: str
    read_write: bool
    source: str = ""


@dataclass(frozen=True)
class NetworkAttachment:
    aliases: tuple[str, ...]
    ip_address: str


@dataclass(frozen=True)
class ContainerSnapshot:
    container_id: str
    labels: Mapping[str, str]
    state: str
    ports: Mapping[str, object]
    networks: Mapping[str, NetworkAttachment]
    mounts: tuple[MountSnapshot, ...]
    hostname: str


@dataclass(frozen=True)
class NetworkSnapshot:
    name: str
    labels: Mapping[str, str]
    internal: bool
    container_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class VolumeSnapshot:
    name: str
    labels: Mapping[str, str] | None
    container_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class DockerSnapshot:
    containers: tuple[ContainerSnapshot, ...]
    networks: tuple[NetworkSnapshot, ...]
    volumes: tuple[VolumeSnapshot, ...]


@dataclass(frozen=True)
class MongoSnapshot:
    database: str
    username: str
    auth_database: str
    configured_host: str
    configured_port: int
    connected: bool
    authenticated_users: tuple[tuple[str, str], ...]
    connected_ip: str
    connected_port: int


@dataclass(frozen=True)
class RuntimeIdentityReport:
    project: str
    services: tuple[str, ...]
    gateway_host_ip: str
    gateway_host_port: int
    database: str
    mongo_user: str
    mongo_server_matches_test_container: bool


CommandRunner = Callable[[Sequence[str], float], str]


def docker_command(arguments: Sequence[str]) -> list[str]:
    """Aplica solo la modalidad Docker explícitamente permitida."""
    if not arguments or arguments[0] != "docker":
        raise RuntimeValidationError("Comando Docker no permitido")
    mode = os.environ.get("HTTP_TEST_DOCKER_MODE", "docker")
    if mode == "docker":
        return list(arguments)
    if mode == "sudo":
        return ["sudo", "-n", *arguments]
    raise RuntimeValidationError("HTTP_TEST_DOCKER_MODE debe ser docker o sudo")


def _run_docker(
    command_runner: CommandRunner,
    arguments: Sequence[str],
    timeout: float,
) -> str:
    return command_runner(arguments, timeout)


def run_read_only_command(
    arguments: Sequence[str],
    timeout: float = COMMAND_TIMEOUT_SECONDS,
) -> str:
    """Ejecuta un comando sin shell y descarta diagnósticos potencialmente sensibles."""
    try:
        completed = subprocess.run(
            docker_command(arguments),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeValidationError(
            "Una inspección de solo lectura agotó su timeout"
        ) from None
    except OSError:
        raise RuntimeValidationError(
            "No se pudo ejecutar una inspección de solo lectura"
        ) from None
    if completed.returncode != 0:
        raise RuntimeValidationError(
            "Una inspección de solo lectura terminó con error"
        )
    return completed.stdout


def _safe_json(value: str, *, expected_type: type):
    try:
        result = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        raise RuntimeValidationError(
            "Docker devolvió una observación de solo lectura inválida"
        ) from None
    if not isinstance(result, expected_type):
        raise RuntimeValidationError(
            "Docker devolvió una observación de solo lectura inesperada"
        )
    return result


def _parse_container_inspect(container_id: str, output: str) -> ContainerSnapshot:
    lines = output.splitlines()
    if len(lines) != 6:
        raise RuntimeValidationError(
            "La inspección de un contenedor está incompleta"
        )
    labels = _safe_json(lines[0], expected_type=dict)
    ports = _safe_json(lines[1], expected_type=dict)
    networks_data = _safe_json(lines[2], expected_type=dict)
    state = lines[3].strip()
    mounts_data = _safe_json(lines[4], expected_type=list)
    mounts = [
        MountSnapshot(
            mount_type=str(mount.get("Type", "")),
            name=str(mount.get("Name") or ""),
            destination=str(mount.get("Destination", "")),
            read_write=mount.get("RW") is True,
            source=str(mount.get("Source") or ""),
        )
        for mount in mounts_data
        if isinstance(mount, dict)
    ]
    if len(mounts) != len(mounts_data):
        raise RuntimeValidationError(
            "La inspección de montajes está incompleta"
        )
    networks: dict[str, NetworkAttachment] = {}
    for name, value in networks_data.items():
        if not isinstance(value, dict):
            raise RuntimeValidationError(
                "La inspección de redes está incompleta"
            )
        networks[name] = NetworkAttachment(
            aliases=tuple(value.get("Aliases") or ()),
            ip_address=value.get("IPAddress") or "",
        )
    return ContainerSnapshot(
        container_id=container_id,
        labels=labels,
        state=state,
        ports=ports,
        networks=networks,
        mounts=tuple(mounts),
        hostname="",
    )


def collect_docker_snapshot(
    config: HttpTestConfig,
    *,
    command_runner: CommandRunner = run_read_only_command,
) -> DockerSnapshot:
    """Recopila solo labels, puertos, redes, estado y montajes seleccionados."""
    ids_output = _run_docker(
        command_runner,
        [
            "docker",
            "ps",
            "-aq",
            "--no-trunc",
            "--filter",
            f"label=com.docker.compose.project={EXPECTED_COMPOSE_PROJECT}",
        ],
        COMMAND_TIMEOUT_SECONDS,
    )
    container_ids = [value.strip() for value in ids_output.splitlines() if value.strip()]
    if not container_ids or len(container_ids) != len(set(container_ids)):
        raise RuntimeValidationError(
            "No se obtuvo una identidad única de contenedores HTTP TEST"
        )

    inspect_format = (
        "{{json .Config.Labels}}\n"
        "{{json .NetworkSettings.Ports}}\n"
        "{{json .NetworkSettings.Networks}}\n"
        "{{.State.Status}}\n"
        "{{json .Mounts}}\n"
        "{{.Config.Hostname}}"
    )
    containers = tuple(
        _parse_container_inspect(
            container_id,
            _run_docker(
                command_runner,
                ["docker", "inspect", "--format", inspect_format, container_id],
                COMMAND_TIMEOUT_SECONDS,
            ),
        )
        for container_id in container_ids
    )

    network_names = sorted(
        {network for container in containers for network in container.networks}
    )
    networks: list[NetworkSnapshot] = []
    for name in network_names:
        output = _run_docker(
            command_runner,
            [
                "docker",
                "network",
                "inspect",
                "--format",
                '{{json .Labels}}{{"\\n"}}{{.Internal}}{{"\\n"}}{{json .Containers}}',
                name,
            ],
            COMMAND_TIMEOUT_SECONDS,
        )
        lines = output.splitlines()
        if len(lines) != 3:
            raise RuntimeValidationError(
                "La inspección de una red está incompleta"
            )
        labels = _safe_json(lines[0], expected_type=dict)
        if lines[1].strip() not in {"true", "false"}:
            raise RuntimeValidationError(
                "Docker devolvió un estado de red inválido"
            )
        attached = _safe_json(lines[2], expected_type=dict)
        networks.append(
            NetworkSnapshot(name, labels, lines[1].strip() == "true", tuple(attached))
        )

    volume_names = sorted(
        {
            mount.name
            for container in containers
            for mount in container.mounts
            if mount.mount_type == "volume"
        }
    )
    volumes: list[VolumeSnapshot] = []
    for name in volume_names:
        output = _run_docker(
            command_runner,
            [
                "docker",
                "volume",
                "inspect",
                "--format",
                "{{json .Labels}}",
                name,
            ],
            COMMAND_TIMEOUT_SECONDS,
        )
        labels = _safe_json(output.strip(), expected_type=(dict, type(None)))
        references = _run_docker(
            command_runner,
            [
                "docker",
                "ps",
                "-aq",
                "--no-trunc",
                "--filter",
                f"volume={name}",
            ],
            COMMAND_TIMEOUT_SECONDS,
        )
        volumes.append(
            VolumeSnapshot(
                name,
                labels,
                tuple(value.strip() for value in references.splitlines() if value.strip()),
            )
        )

    snapshot = DockerSnapshot(
        containers=containers,
        networks=tuple(networks),
        volumes=tuple(volumes),
    )
    validate_docker_snapshot(config, snapshot)
    return snapshot


def _container_by_service(
    snapshot: DockerSnapshot,
) -> dict[str, ContainerSnapshot]:
    by_service: dict[str, list[ContainerSnapshot]] = {}
    for container in snapshot.containers:
        service = container.labels.get("com.docker.compose.service", "")
        by_service.setdefault(service, []).append(container)
    if set(by_service) != EXPECTED_SERVICES:
        raise RuntimeValidationError(
            "El proyecto HTTP TEST contiene servicios faltantes o inesperados"
        )
    if any(len(containers) != 1 for containers in by_service.values()):
        raise RuntimeValidationError(
            "La correspondencia servicio-contenedor no es inequívoca"
        )
    return {service: values[0] for service, values in by_service.items()}


def _label_path_matches(value: str, expected: Path) -> bool:
    paths = [part.strip() for part in value.split(",") if part.strip()]
    try:
        return len(paths) == 1 and Path(paths[0]).resolve() == expected.resolve()
    except (OSError, RuntimeError):
        return False


def _bindings(ports: Mapping[str, object]) -> list[tuple[str, str, str]]:
    result: list[tuple[str, str, str]] = []
    for target, mappings in ports.items():
        if mappings in (None, []):
            continue
        if not isinstance(mappings, list):
            raise RuntimeValidationError("El mapeo de puertos Docker es inválido")
        for mapping in mappings:
            if not isinstance(mapping, dict):
                raise RuntimeValidationError("El mapeo de puertos Docker es inválido")
            result.append(
                (
                    target,
                    str(mapping.get("HostIp", "")),
                    str(mapping.get("HostPort", "")),
                )
            )
    return result


def validate_docker_snapshot(
    config: HttpTestConfig,
    snapshot: DockerSnapshot,
) -> RuntimeIdentityReport:
    """Valida labels, identidad, estado, puertos, redes y volumen."""
    if (
        config.base_url != EXPECTED_BASE_URL
        or config.compose_project != EXPECTED_COMPOSE_PROJECT
        or config.database != EXPECTED_DATABASE
        or config.compose_file.name != EXPECTED_COMPOSE_FILE
    ):
        raise RuntimeValidationError(
            "La configuración no identifica el entorno HTTP TEST aprobado"
        )

    services = _container_by_service(snapshot)
    all_ids = [container.container_id for container in snapshot.containers]
    if any(not value for value in all_ids) or len(all_ids) != len(set(all_ids)):
        raise RuntimeValidationError("La identidad de contenedores es ambigua")

    for service, container in services.items():
        labels = container.labels
        if labels.get("com.docker.compose.project") != EXPECTED_COMPOSE_PROJECT:
            raise RuntimeValidationError("Un contenedor pertenece a otro proyecto")
        if labels.get("com.docker.compose.service") != service:
            raise RuntimeValidationError("Label de servicio Docker inconsistente")
        if not _label_path_matches(
            labels.get("com.docker.compose.project.config_files", ""),
            config.compose_file,
        ):
            raise RuntimeValidationError(
                "Los contenedores no declaran el Compose aprobado"
            )
        if not _label_path_matches(
            labels.get("com.docker.compose.project.working_dir", ""),
            config.compose_file.parent,
        ):
            raise RuntimeValidationError(
                "El directorio de proyecto Compose no coincide"
            )
        if container.state != "running":
            raise RuntimeValidationError(
                "Todos los contenedores HTTP TEST deben estar ejecutándose"
            )

    expected_networks = {
        "app_net": f"{EXPECTED_COMPOSE_PROJECT}_app_net",
        "db_net": f"{EXPECTED_COMPOSE_PROJECT}_db_net",
    }
    expected_by_service = {
        "gateway-service": {expected_networks["app_net"]},
        "crud-service": {
            expected_networks["app_net"],
            expected_networks["db_net"],
        },
        "db": {expected_networks["db_net"]},
    }
    for service, container in services.items():
        if set(container.networks) != expected_by_service[service]:
            raise RuntimeValidationError(
                "La membresía de redes no coincide con el aislamiento HTTP TEST"
            )

    network_by_name = {network.name: network for network in snapshot.networks}
    if set(network_by_name) != set(expected_networks.values()):
        raise RuntimeValidationError("Hay redes HTTP TEST faltantes o inesperadas")
    for logical_name, actual_name in expected_networks.items():
        network = network_by_name[actual_name]
        if (
            network.labels.get("com.docker.compose.project")
            != EXPECTED_COMPOSE_PROJECT
            or network.labels.get("com.docker.compose.network") != logical_name
        ):
            raise RuntimeValidationError("Label de red Docker inconsistente")
        if network.internal != (logical_name == "db_net"):
            raise RuntimeValidationError(
                "El carácter interno de las redes no coincide"
            )

    aliases = {
        "gateway-service": (expected_networks["app_net"], "gateway-service"),
        "crud-service": (expected_networks["app_net"], "crud-service"),
        "db": (expected_networks["db_net"], "db"),
    }
    for service, (network, alias) in aliases.items():
        attachment = services[service].networks[network]
        if alias not in attachment.aliases or not attachment.ip_address:
            raise RuntimeValidationError(
                "Alias o dirección observada de red incompleta"
            )
        try:
            ipaddress.ip_address(attachment.ip_address)
        except ValueError:
            raise RuntimeValidationError(
                "Docker devolvió una dirección de red inválida"
            ) from None

    expected_network_containers = {
        expected_networks["app_net"]: {
            services["gateway-service"].container_id,
            services["crud-service"].container_id,
        },
        expected_networks["db_net"]: {
            services["crud-service"].container_id,
            services["db"].container_id,
        },
    }
    for network_name, expected_ids in expected_network_containers.items():
        if set(network_by_name[network_name].container_ids) != expected_ids:
            raise RuntimeValidationError(
                "Una red HTTP TEST contiene contenedores ajenos o inesperados"
            )

    expected_gateway_bindings = [
        ("8000/tcp", "127.0.0.1", "18080")
    ]
    if _bindings(services["gateway-service"].ports) != expected_gateway_bindings:
        raise RuntimeValidationError(
            "Gateway no publica exclusivamente 127.0.0.1:18080 -> 8000/tcp"
        )
    if _bindings(services["db"].ports) or _bindings(services["crud-service"].ports):
        raise RuntimeValidationError(
            "MongoDB y MS3 no deben publicar puertos hacia el host"
        )

    db_mounts = services["db"].mounts
    data_mounts = [
        mount
        for mount in db_mounts
        if mount.mount_type == "volume" and mount.destination == "/data/db"
    ]
    if len(data_mounts) != 1:
        raise RuntimeValidationError(
            "El volumen de datos de MongoDB no es inequívoco"
        )
    data_volume = data_mounts[0]
    expected_volume_name = f"{EXPECTED_COMPOSE_PROJECT}_mongo_data"
    if data_volume.name != expected_volume_name or not data_volume.read_write:
        raise RuntimeValidationError(
            "El volumen de MongoDB no corresponde al proyecto TEST"
        )
    config_mounts = [
        mount for mount in db_mounts if mount.destination == "/data/configdb"
    ]
    bind_mounts = [
        mount
        for mount in db_mounts
        if mount.destination == "/opt/provision_mongo_users.js"
    ]
    allowed_destinations = {"/data/db", "/data/configdb", "/opt/provision_mongo_users.js"}
    if (
        {mount.destination for mount in db_mounts} != allowed_destinations
        or len(db_mounts) != 3
        or len(config_mounts) != 1
        or config_mounts[0].mount_type != "volume"
        or config_mounts[0].read_write is not True
        or not config_mounts[0].name
        or config_mounts[0].name == expected_volume_name
        or len(bind_mounts) != 1
        or bind_mounts[0].mount_type != "bind"
        or bind_mounts[0].read_write
        or Path(bind_mounts[0].source).resolve()
        != (config.compose_file.parent / "scripts" / "provision_mongo_users.js").resolve()
    ):
        raise RuntimeValidationError(
            "Los montajes de MongoDB no coinciden con el Compose aprobado"
        )
    if services["crud-service"].mounts or services["gateway-service"].mounts:
        raise RuntimeValidationError(
            "MS1 y MS3 no deben tener montajes runtime adicionales"
        )

    volume_by_name = {volume.name: volume for volume in snapshot.volumes}
    anonymous_name = config_mounts[0].name
    if set(volume_by_name) != {expected_volume_name, anonymous_name}:
        raise RuntimeValidationError("Los volúmenes de MongoDB son inesperados")
    volume_labels = volume_by_name[expected_volume_name].labels
    if (
        volume_labels is None
        or volume_labels.get("com.docker.compose.project")
        != EXPECTED_COMPOSE_PROJECT
        or volume_labels.get("com.docker.compose.volume") != "mongo_data"
    ):
        raise RuntimeValidationError("Label del volumen MongoDB inconsistente")
    if volume_by_name[expected_volume_name].container_ids != (
        services["db"].container_id,
    ):
        raise RuntimeValidationError(
            "El volumen principal de MongoDB no está aislado en el contenedor TEST"
        )
    config_volume = volume_by_name[anonymous_name]
    config_project = (config_volume.labels or {}).get(
        "com.docker.compose.project"
    )
    if (
        len(anonymous_name) != 64
        or any(character not in "0123456789abcdefABCDEF" for character in anonymous_name)
        or config_project not in (None, EXPECTED_COMPOSE_PROJECT)
        or config_volume.container_ids != (services["db"].container_id,)
    ):
        raise RuntimeValidationError(
            "El volumen anónimo de configuración no está aislado"
        )

    return RuntimeIdentityReport(
        project=EXPECTED_COMPOSE_PROJECT,
        services=tuple(sorted(services)),
        gateway_host_ip="127.0.0.1",
        gateway_host_port=18080,
        database=EXPECTED_DATABASE,
        mongo_user="pdf_ms3_test",
        mongo_server_matches_test_container=False,
    )


def validate_mongo_snapshot(
    config: HttpTestConfig,
    docker: DockerSnapshot,
    mongo: MongoSnapshot,
) -> bool:
    """Exige URI efectiva de TEST y conexión al IP observado de su contenedor db."""
    if config.database != EXPECTED_DATABASE:
        raise RuntimeValidationError("La base efectiva no es HTTP TEST")
    services = _container_by_service(docker)
    db_network = f"{EXPECTED_COMPOSE_PROJECT}_db_net"
    expected_ip = services["db"].networks[db_network].ip_address
    try:
        actual_ip = str(ipaddress.ip_address(mongo.connected_ip))
        test_ip = str(ipaddress.ip_address(expected_ip))
    except ValueError:
        raise RuntimeValidationError(
            "La conexión MongoDB no reporta una dirección válida"
        ) from None

    if (
        mongo.database != EXPECTED_DATABASE
        or mongo.username != "pdf_ms3_test"
        or mongo.auth_database != EXPECTED_DATABASE
        or mongo.configured_host.lower() != "db"
        or mongo.configured_port != 27017
        or not mongo.connected
        or ("pdf_ms3_test", EXPECTED_DATABASE) not in mongo.authenticated_users
        or actual_ip != test_ip
        or mongo.connected_port != 27017
    ):
        raise RuntimeValidationError(
            "La conexión efectiva de MS3 no corresponde a MongoDB HTTP TEST"
        )
    return True


def validate_gateway_url(value: str) -> None:
    """Valida el upstream efectivo observado en Gateway sin revelar otras settings."""
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme == "http"
            and parsed.hostname == "crud-service"
            and parsed.port == 8000
            and parsed.username is None
            and parsed.password is None
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        raise RuntimeValidationError(
            "El Gateway no apunta al servicio CRUD HTTP TEST esperado"
        )


def validate_mongo_probe_observations(
    *,
    configured_host: str,
    configured_port: int,
    resolved_addresses: Sequence[str],
    expected_ip: str,
    connected_address: tuple[str, int],
    authenticated_users: Sequence[tuple[str, str]],
    database: str,
    username: str,
) -> bool:
    """Comprueba resolución única y socket conectado al IP TEST literal."""
    try:
        resolved = {str(ipaddress.ip_address(address)) for address in resolved_addresses}
        expected = str(ipaddress.ip_address(expected_ip))
        connected = str(ipaddress.ip_address(connected_address[0]))
    except ValueError:
        return False
    return (
        configured_host.lower() == "db"
        and configured_port == 27017
        and resolved == {expected}
        and connected == expected
        and connected_address[1] == 27017
        and database == EXPECTED_DATABASE
        and username == "pdf_ms3_test"
        and ("pdf_ms3_test", EXPECTED_DATABASE) in authenticated_users
    )


def validate_runtime_snapshots(
    config: HttpTestConfig,
    docker: DockerSnapshot,
    mongo: MongoSnapshot,
) -> RuntimeIdentityReport:
    report = validate_docker_snapshot(config, docker)
    matches = validate_mongo_snapshot(config, docker, mongo)
    return RuntimeIdentityReport(
        **{
            **report.__dict__,
            "mongo_server_matches_test_container": matches,
        }
    )


_MONGO_PROBE = r'''
import ipaddress
import json
import socket
import sys

try:
    from pymongo import MongoClient
    from pymongo.uri_parser import parse_uri
    from src.config.config import settings

    uri = settings.mongo_url
    parsed = parse_uri(uri)
    options = {key.lower(): value for key, value in parsed["options"].items()}
    hosts = parsed["nodelist"]
    database = settings.mongo_db_dev
    username = parsed.get("username") or ""
    auth_database = options.get("authsource", parsed.get("database") or "")
    if (
        database != "pdf_database_test"
        or parsed.get("database") != "pdf_database_test"
        or username != "pdf_ms3_test"
        or auth_database != "pdf_database_test"
        or len(hosts) != 1
        or hosts[0][0].lower() != "db"
        or hosts[0][1] != 27017
        or set(options) - {"authsource"}
    ):
        raise ValueError

    expected_ip = ipaddress.ip_address(sys.argv[1])
    resolved = {
        str(ipaddress.ip_address(record[4][0]))
        for record in socket.getaddrinfo(
            "db", 27017, type=socket.SOCK_STREAM
        )
    }
    if resolved != {str(expected_ip)}:
        raise ValueError

    with MongoClient(
        host=str(expected_ip),
        port=27017,
        username=username,
        password=parsed.get("password"),
        authSource=auth_database,
        directConnection=True,
        serverSelectionTimeoutMS=4000,
        connectTimeoutMS=3000,
        socketTimeoutMS=4000,
        retryReads=False,
    ) as client:
        client.admin.command("ping")
        status = client.admin.command("connectionStatus")
        authenticated = {
            (entry.get("user"), entry.get("db"))
            for entry in status.get("authInfo", {}).get("authenticatedUsers", [])
        }
        address = client.address
        actual_ip = ipaddress.ip_address(address[0])
        if (
            ("pdf_ms3_test", "pdf_database_test") not in authenticated
            or actual_ip != expected_ip
            or address[1] != 27017
        ):
            raise ValueError

    print(json.dumps({
        "ok": True,
        "database": database,
        "username": username,
        "auth_database": auth_database,
        "configured_host": hosts[0][0],
        "configured_port": hosts[0][1],
        "connected": True,
        "authenticated_users": [["pdf_ms3_test", "pdf_database_test"]],
        "connected_ip": str(actual_ip),
        "connected_port": 27017,
    }))
except Exception:
    print('{"ok": false}')
    sys.exit(2)
'''


def _collect_mongo_snapshot(
    crud_container_id: str,
    expected_db_ip: str,
    *,
    command_runner: CommandRunner,
) -> MongoSnapshot:
    output = _run_docker(
        command_runner,
        [
            "docker",
            "exec",
            crud_container_id,
            "uv",
            "run",
            "--no-sync",
            "python",
            "-c",
            _MONGO_PROBE,
            expected_db_ip,
        ],
        MONGO_COMMAND_TIMEOUT_SECONDS,
    )
    result = _safe_json(output.strip(), expected_type=dict)
    if result.get("ok") is not True:
        raise RuntimeValidationError(
            "La conexión MongoDB efectiva de MS3 no superó la validación"
        )
    return MongoSnapshot(
        database=str(result.get("database", "")),
        username=str(result.get("username", "")),
        auth_database=str(result.get("auth_database", "")),
        configured_host=str(result.get("configured_host", "")),
        configured_port=int(result.get("configured_port", 0)),
        connected=result.get("connected") is True,
        authenticated_users=tuple(
            (str(user), str(database))
            for user, database in result.get("authenticated_users", [])
        ),
        connected_ip=str(result.get("connected_ip", "")),
        connected_port=int(result.get("connected_port", 0)),
    )


def validate_runtime_environment(
    config: HttpTestConfig,
    *,
    command_runner: CommandRunner = run_read_only_command,
) -> RuntimeIdentityReport:
    """Inspecciona el entorno TEST y su conexión Mongo efectiva, solo lectura."""
    docker = collect_docker_snapshot(config, command_runner=command_runner)
    services = _container_by_service(docker)
    gateway_output = _run_docker(
        command_runner,
        [
            "docker",
            "exec",
            services["gateway-service"].container_id,
            "uv",
            "run",
            "--no-sync",
            "python",
            "-c",
            "from src.config.config import get_settings; print(get_settings().MS3_URL)",
        ],
        COMMAND_TIMEOUT_SECONDS,
    )
    validate_gateway_url(gateway_output.strip())
    db_network = f"{EXPECTED_COMPOSE_PROJECT}_db_net"
    expected_ip = services["db"].networks[db_network].ip_address
    mongo = _collect_mongo_snapshot(
        services["crud-service"].container_id,
        expected_ip,
        command_runner=command_runner,
    )
    return validate_runtime_snapshots(config, docker, mongo)
