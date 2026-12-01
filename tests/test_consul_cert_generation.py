"""Contract tests for the local Consul TLS material generator."""

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
GENERATOR = REPOSITORY_ROOT / "scripts" / "generate_consul_certs.py"
SERVER_CONFIG = REPOSITORY_ROOT / "consul" / "server.hcl"
ARTIFACTS = ("ca.pem", "ca-key.pem", "consul.pem", "consul-key.pem")
HCL_CERTIFICATE_PATHS = {
    "ca_file": "/consul/tls/ca.pem",
    "cert_file": "/consul/tls/consul.pem",
    "key_file": "/consul/tls/consul-key.pem",
}


def _run_generator(output_dir: Path, *, env=None) -> subprocess.CompletedProcess:
    assert GENERATOR.is_file(), (
        "Consul certificate generator is not implemented at "
        f"{GENERATOR.relative_to(REPOSITORY_ROOT)}"
    )
    if shutil.which("openssl") is None:
        pytest.skip("OpenSSL CLI is required to validate generated X.509 material")

    return subprocess.run(
        [
            sys.executable,
            str(GENERATOR),
            "--output-dir",
            str(output_dir),
        ],
        cwd=REPOSITORY_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _openssl(*arguments: str) -> subprocess.CompletedProcess:
    executable = shutil.which("openssl")
    assert executable is not None
    return subprocess.run(
        [executable, *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def _configured_hcl_path(field: str) -> str:
    config = SERVER_CONFIG.read_text(encoding="utf-8")
    match = re.search(rf'(?m)^\s*{field}\s*=\s*"([^"]+)"', config)
    assert match is not None, f"Missing {field} in consul/server.hcl"
    return match.group(1)


def _generate(output_dir: Path) -> None:
    result = _run_generator(output_dir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert {path.name for path in output_dir.iterdir()} >= set(ARTIFACTS)


def test_generates_a_private_ca_and_a_server_certificate_signed_by_it(
    tmp_path: Path,
):
    output_dir = tmp_path / "tls-material"
    output_dir.mkdir()
    _generate(output_dir)

    ca_details = _openssl(
        "x509", "-in", str(output_dir / "ca.pem"), "-noout", "-text"
    )
    assert ca_details.returncode == 0, ca_details.stderr
    assert "CA:TRUE" in ca_details.stdout

    self_signed_ca = _openssl(
        "verify",
        "-check_ss_sig",
        "-CAfile",
        str(output_dir / "ca.pem"),
        str(output_dir / "ca.pem"),
    )
    assert self_signed_ca.returncode == 0, self_signed_ca.stdout + self_signed_ca.stderr

    chain = _openssl(
        "verify",
        "-CAfile",
        str(output_dir / "ca.pem"),
        str(output_dir / "consul.pem"),
    )
    assert chain.returncode == 0, chain.stdout + chain.stderr

    ca_key = _openssl("pkey", "-in", str(output_dir / "ca-key.pem"), "-pubout")
    ca_certificate_key = _openssl(
        "x509", "-in", str(output_dir / "ca.pem"), "-pubkey", "-noout"
    )
    assert ca_key.returncode == ca_certificate_key.returncode == 0
    assert ca_key.stdout == ca_certificate_key.stdout

    server_key = _openssl(
        "pkey", "-in", str(output_dir / "consul-key.pem"), "-pubout"
    )
    server_certificate_key = _openssl(
        "x509", "-in", str(output_dir / "consul.pem"), "-pubkey", "-noout"
    )
    assert server_key.returncode == server_certificate_key.returncode == 0
    assert server_key.stdout == server_certificate_key.stdout


def test_server_certificate_has_only_the_internal_consul_dns_san_and_server_auth(
    tmp_path: Path,
):
    output_dir = tmp_path / "tls-material"
    output_dir.mkdir()
    _generate(output_dir)

    details = _openssl(
        "x509",
        "-in",
        str(output_dir / "consul.pem"),
        "-noout",
        "-text",
    )
    assert details.returncode == 0, details.stderr
    assert "DNS:consul" in details.stdout
    assert "DNS:localhost" not in details.stdout
    assert "IP Address:127.0.0.1" not in details.stdout
    assert "TLS Web Server Authentication" in details.stdout

    san_section = details.stdout.split("X509v3 Subject Alternative Name:", 1)[1]
    san_line = san_section.splitlines()[1].strip()
    assert san_line == "DNS:consul"


def test_configurable_output_directory_matches_consul_server_hcl_paths(
    tmp_path: Path,
):
    output_dir = tmp_path / "custom-output"
    output_dir.mkdir()
    _generate(output_dir)

    for field, container_path in HCL_CERTIFICATE_PATHS.items():
        assert _configured_hcl_path(field) == container_path
        assert (output_dir / PurePosixPath(container_path).name).is_file()

    assert not (REPOSITORY_ROOT / "pki").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX private-file mode bits are required")
def test_private_keys_are_created_with_restrictive_permissions(tmp_path: Path):
    output_dir = tmp_path / "tls-material"
    output_dir.mkdir()
    _generate(output_dir)

    for key_name in ("ca-key.pem", "consul-key.pem"):
        mode = (output_dir / key_name).stat().st_mode & 0o777
        assert mode & 0o077 == 0


def test_repeated_generation_never_overwrites_existing_crypto_material(
    tmp_path: Path,
):
    output_dir = tmp_path / "tls-material"
    output_dir.mkdir()
    _generate(output_dir)
    before = {
        name: hashlib.sha256((output_dir / name).read_bytes()).digest()
        for name in ARTIFACTS
    }

    # A safe generator may no-op or reject repetition; existing bytes must remain.
    _run_generator(output_dir)

    after = {
        name: hashlib.sha256((output_dir / name).read_bytes()).digest()
        for name in ARTIFACTS
    }
    assert after == before


def test_incomplete_existing_material_is_rejected_without_overwrite_or_completion(
    tmp_path: Path,
):
    output_dir = tmp_path / "incomplete"
    output_dir.mkdir()
    existing_ca = output_dir / "ca.pem"
    existing_ca.write_bytes(b"pre-existing CA material")

    result = _run_generator(output_dir)

    assert result.returncode != 0
    assert existing_ca.read_bytes() == b"pre-existing CA material"
    assert {path.name for path in output_dir.iterdir()} == {"ca.pem"}


def test_openssl_failure_is_reported_without_leaving_partial_material(
    tmp_path: Path,
):
    output_dir = tmp_path / "failed-generation"
    output_dir.mkdir()
    env = os.environ.copy()
    env["OPENSSL_CONF"] = str(tmp_path / "missing-openssl.cnf")

    result = _run_generator(output_dir, env=env)

    assert result.returncode != 0
    assert list(output_dir.iterdir()) == []
