"""Create private first-run credentials and provision local Consul ACLs."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sys
from urllib.parse import quote

from scripts.consul_admin_bootstrap import ConsulACLBootstrapper
from scripts.consul_acl_provisioning import ConsulACLProvisioner
from scripts.generate_consul_certs import generate as generate_consul_certs


ROOT = Path(__file__).resolve().parents[1]
IDENTITIES = {
    "application": "pdf_ms3_app",
    "async_processing": "pdf_async_processing",
    "backup": "pdf_mongo_backup",
    "restore": "pdf_mongo_restore",
    "restore_validation": "pdf_mongo_restore_validation",
    "inspector": "pdf_mongo_inspector",
    "testing": "pdf_ms3_test",
}


def _acl_credential_dir(project_name: str | None = None) -> Path:
    name = project_name or os.environ.get("COMPOSE_PROJECT_NAME", "pdfinfraestructure")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
        raise ValueError("Compose project name is not safe for a credential path")
    return ROOT / ".secrets" / "consul" / "acl" / name


def _set_env_value(text: str, name: str, value: str) -> str:
    lines = text.splitlines()
    prefix = f"{name}="
    matches = [index for index, line in enumerate(lines) if line.startswith(prefix)]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one {name} entry in .env.example")
    lines[matches[0]] = prefix + value
    return "\n".join(lines) + "\n"


def generate_environment(
    example_file: Path, role_matrix_file: Path, output_file: Path
) -> None:
    """Create a new .env once; never replace operator-owned configuration."""
    if output_file.exists():
        raise FileExistsError(f"{output_file.name} already exists; refusing overwrite")
    text = example_file.read_text(encoding="utf-8")
    matrix = json.loads(role_matrix_file.read_text(encoding="utf-8"))
    if matrix.get("version") != 1 or set(IDENTITIES) - set(matrix.get("identities", {})):
        raise ValueError("The approved Mongo role matrix is incomplete")

    passwords = {user: secrets.token_urlsafe(36) for user in IDENTITIES.values()}
    root_password = secrets.token_urlsafe(36)
    async_root_password = secrets.token_urlsafe(36)
    values = {
        "MONGO_INITDB_ROOT_USERNAME": "pdfinfra_root",
        "MONGO_INITDB_ROOT_PASSWORD": root_password,
        "INTEGRATION_MONGO_ROOT_USERNAME": "pdfinfra_async_root",
        "INTEGRATION_MONGO_ROOT_PASSWORD": async_root_password,
        "INTEGRATION_MONGO_APP_PASSWORD": passwords["pdf_async_processing"],
        "MONGO_URL": (
            f"mongodb://pdf_ms3_app:{quote(passwords['pdf_ms3_app'], safe='')}"
            "@localhost:27018/pdf_database_dev?authSource=pdf_database_dev"
        ),
        "MONGO_URL_DOCKER": (
            f"mongodb://pdf_ms3_app:{quote(passwords['pdf_ms3_app'], safe='')}"
            "@db:27017/pdf_database_dev?authSource=pdf_database_dev&appName=pdfcrudservice"
        ),
        "MONGO_WORKER_URL_DOCKER": (
            f"mongodb://pdf_ms3_app:{quote(passwords['pdf_ms3_app'], safe='')}"
            "@db:27017/pdf_database_dev?authSource=pdf_database_dev&appName=pdf-worker"
        ),
        "MONGO_TEST_URL": (
            f"mongodb://pdf_ms3_test:{quote(passwords['pdf_ms3_test'], safe='')}"
            "@localhost:27018/pdf_database_test?authSource=pdf_database_test"
        ),
        "MONGO_TEST_URL_DOCKER": (
            f"mongodb://pdf_ms3_test:{quote(passwords['pdf_ms3_test'], safe='')}"
            "@db:27017/pdf_database_test?authSource=pdf_database_test"
        ),
        "MONGO_INSPECTOR_URL_DOCKER": (
            f"mongodb://pdf_mongo_inspector:{quote(passwords['pdf_mongo_inspector'], safe='')}"
            "@db:27017/admin?authSource=admin"
        ),
        "PROVISION_MONGO_ROLE_MATRIX_JSON": json.dumps(
            matrix, separators=(",", ":"), ensure_ascii=True
        ),
        "PROVISION_MONGO_CONFIG_JSON": json.dumps(
            {
                "databases": {
                    "application": "pdf_database_dev",
                    "async_processing": "pdf_async_processing",
                    "testing": "pdf_database_test",
                    "restore": "stage7_restore",
                },
                "users": IDENTITIES,
            },
            separators=(",", ":"),
        ),
        "PROVISION_MONGO_PASSWORDS_JSON": json.dumps(
            passwords, separators=(",", ":")
        ),
        "CONSUL_TLS_GID": str(os.getgid() if os.name == "posix" else 1000),
        "LOCAL_SETUP_UID": str(os.getuid() if os.name == "posix" else 1000),
        "LOCAL_SETUP_GID": str(os.getgid() if os.name == "posix" else 1000),
        "COMPOSE_PROJECT_NAME": f"stage7-repro-{secrets.token_hex(4)}",
        "TRAEFIK_PUBLIC_HOST_PORT": "18081",
    }
    for name, value in values.items():
        text = _set_env_value(text, name, value)

    output_file.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(
        output_file,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o600,
    )
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
    if os.name != "nt":
        output_file.chmod(0o600)


def provision_consul() -> None:
    ca_file = ROOT / ".secrets" / "consul" / "tls" / "ca.pem"
    if not ca_file.is_file():
        raise RuntimeError("Consul CA missing; run the init command first")
    secret_dir = _acl_credential_dir()
    secret_dir.mkdir(parents=True, exist_ok=True)
    admin_path = secret_dir / "admin.token"
    with ConsulACLBootstrapper(
        consul_url=os.environ.get("CONSUL_SETUP_URL", "https://consul:8501"),
        ca_file=ca_file,
        credential_file=admin_path,
        timeout=5,
    ) as bootstrapper:
        admin = bootstrapper.ensure_bootstrapped()
    with ConsulACLProvisioner(
        consul_url=os.environ.get("CONSUL_SETUP_URL", "https://consul:8501"),
        ca_file=ca_file,
        admin_credential=admin,
        credential_dir=secret_dir,
        policy_dir=ROOT / "consul" / "policies",
        timeout=5,
    ) as provisioner:
        runtime = provisioner.provision()
    _update_env_tokens(runtime.ms2_token, runtime.traefik_token)
    print("Consul bootstrap and least-privilege runtime ACL provisioning complete.")


def _update_env_tokens(ms2_token: str, traefik_token: str) -> None:
    env_file = ROOT / ".env"
    if not env_file.is_file():
        raise RuntimeError(".env missing; run the init command first")
    text = env_file.read_text(encoding="utf-8")
    text = _set_env_value(text, "CONSUL_MS2_TOKEN", ms2_token)
    text = _set_env_value(text, "CONSUL_TRAEFIK_TOKEN", traefik_token)
    temporary = env_file.with_suffix(".env.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
    os.replace(temporary, env_file)
    if os.name != "nt":
        env_file.chmod(0o600)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("init", help="generate local .env and Consul TLS")
    subparsers.add_parser("provision-consul", help="bootstrap local Consul ACLs")
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "init":
            output = ROOT / ".env"
            generate_environment(
                ROOT / ".env.example",
                ROOT / "tests" / "mongo_privileges" / "roles.json",
                output,
            )
            try:
                generate_consul_certs(ROOT / ".secrets" / "consul" / "tls")
            except Exception:
                output.unlink(missing_ok=True)
                raise
            print("Created private .env and Consul TLS material.")
        else:
            provision_consul()
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Local setup failed: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        # Third-party/helper failures may include request context. Do not emit
        # raw exception details in a credential-provisioning command.
        print(
            f"Local setup failed ({type(error).__name__}); "
            "review the isolated setup state without printing secrets.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
