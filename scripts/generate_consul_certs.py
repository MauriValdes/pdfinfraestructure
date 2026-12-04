#!/usr/bin/env python3
"""Generate local Consul server TLS material using the OpenSSL CLI."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SERVER_CONFIG = REPOSITORY_ROOT / "consul" / "server.hcl"
CA_KEY_NAME = "ca-key.pem"


class CertificateGenerationError(Exception):
    """Sanitized certificate generation failure."""


def _run_openssl(executable: str, *arguments: str) -> str:
    try:
        result = subprocess.run(
            [executable, *arguments],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        raise CertificateGenerationError("Unable to execute OpenSSL") from None

    if result.returncode != 0:
        raise CertificateGenerationError("OpenSSL certificate operation failed")
    return result.stdout


def _configured_tls_paths() -> dict[str, str]:
    try:
        source = SERVER_CONFIG.read_text(encoding="utf-8")
    except OSError:
        raise CertificateGenerationError(
            "Unable to read the Consul server TLS configuration"
        ) from None

    values = {}
    for field in ("ca_file", "cert_file", "key_file"):
        match = re.search(rf'(?m)^\s*{field}\s*=\s*"([^"]+)"', source)
        if match is None:
            raise CertificateGenerationError(
                "Consul server TLS paths are incomplete"
            )
        values[field] = match.group(1)

    if any(not PurePosixPath(path).is_absolute() for path in values.values()):
        raise CertificateGenerationError(
            "Consul server TLS paths must be absolute"
        )
    return values


def _artifact_names() -> tuple[str, str, str, str]:
    paths = _configured_tls_paths()
    names = (
        CA_KEY_NAME,
        PurePosixPath(paths["ca_file"]).name,
        PurePosixPath(paths["cert_file"]).name,
        PurePosixPath(paths["key_file"]).name,
    )
    if len(set(names)) != len(names) or any(not name for name in names):
        raise CertificateGenerationError("Consul TLS artifact names are invalid")
    return names


def _matching_public_keys(
    executable: str, certificate: Path, private_key: Path
) -> bool:
    cert_output = _run_openssl(
        executable,
        "x509",
        "-in",
        str(certificate),
        "-pubkey",
        "-noout",
    )
    key_output = _run_openssl(
        executable,
        "pkey",
        "-in",
        str(private_key),
        "-pubout",
    )
    return cert_output == key_output


def _validate_material(
    executable: str,
    directory: Path,
    names: tuple[str, str, str, str],
) -> None:
    ca_key, ca_cert, server_cert, server_key = (
        directory / name for name in names
    )
    if os.name == "posix" and (
        ca_key.stat().st_mode & 0o077 or server_key.stat().st_mode & 0o007
    ):
        raise CertificateGenerationError(
            "Private key permissions are not restrictive"
        )

    ca_details = _run_openssl(
        executable, "x509", "-in", str(ca_cert), "-noout", "-text"
    )
    if "CA:TRUE" not in ca_details:
        raise CertificateGenerationError("Generated CA certificate is invalid")

    _run_openssl(
        executable,
        "verify",
        "-check_ss_sig",
        "-CAfile",
        str(ca_cert),
        str(ca_cert),
    )
    _run_openssl(
        executable,
        "verify",
        "-CAfile",
        str(ca_cert),
        str(server_cert),
    )

    if not _matching_public_keys(executable, ca_cert, ca_key):
        raise CertificateGenerationError("Generated CA key does not match")
    if not _matching_public_keys(executable, server_cert, server_key):
        raise CertificateGenerationError("Generated server key does not match")

    server_details = _run_openssl(
        executable, "x509", "-in", str(server_cert), "-noout", "-text"
    )
    if "DNS:consul" not in server_details:
        raise CertificateGenerationError("Server certificate DNS SAN is invalid")
    san_match = re.search(
        r"X509v3 Subject Alternative Name:\s*\n\s*([^\r\n]+)",
        server_details,
    )
    if san_match is None or san_match.group(1).strip() != "DNS:consul":
        raise CertificateGenerationError("Server certificate DNS SAN is invalid")
    if "TLS Web Server Authentication" not in server_details:
        raise CertificateGenerationError("Server certificate usage is invalid")


@contextmanager
def _restrictive_umask():
    if os.name != "posix":
        yield
        return
    previous = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(previous)


def _generate_staged(
    executable: str,
    stage: Path,
    names: tuple[str, str, str, str],
) -> None:
    ca_key, ca_cert, server_cert, server_key = (stage / name for name in names)
    csr = stage / "consul.csr"
    extensions = stage / "consul.ext"

    _run_openssl(
        executable,
        "req",
        "-x509",
        "-newkey",
        "rsa:3072",
        "-sha256",
        "-nodes",
        "-days",
        "365",
        "-keyout",
        str(ca_key),
        "-out",
        str(ca_cert),
        "-subj",
        "/CN=PDF Consul Internal CA",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
    )
    _run_openssl(
        executable,
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        str(server_key),
        "-out",
        str(csr),
        "-subj",
        "/CN=consul",
    )
    extensions.write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectAltName=DNS:consul\n",
        encoding="ascii",
    )
    _run_openssl(
        executable,
        "x509",
        "-req",
        "-in",
        str(csr),
        "-CA",
        str(ca_cert),
        "-CAkey",
        str(ca_key),
        "-CAcreateserial",
        "-out",
        str(server_cert),
        "-days",
        "365",
        "-sha256",
        "-extfile",
        str(extensions),
    )

    if os.name == "posix":
        (stage / names[0]).chmod(0o600)
        (stage / names[1]).chmod(0o644)
        (stage / names[2]).chmod(0o644)
        (stage / names[3]).chmod(0o640)

    _validate_material(executable, stage, names)


def _existing_state(output_dir: Path, names: tuple[str, str, str, str]) -> bool:
    present = [name for name in names if (output_dir / name).exists()]
    if present and len(present) != len(names):
        raise CertificateGenerationError(
            "Output directory contains incomplete Consul TLS material"
        )
    return bool(present)


def _publish(stage: Path, output_dir: Path, names: tuple[str, str, str, str]) -> None:
    published: list[Path] = []
    try:
        for name in names:
            source = stage / name
            destination = output_dir / name
            os.link(source, destination)
            published.append(destination)
    except OSError:
        for destination in published:
            destination.unlink(missing_ok=True)
        raise CertificateGenerationError(
            "Unable to publish complete Consul TLS material"
        ) from None


def generate(output_dir: Path) -> None:
    executable = shutil.which("openssl")
    if executable is None:
        raise CertificateGenerationError("OpenSSL was not found on PATH")

    names = _artifact_names()
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise CertificateGenerationError("Unable to prepare output directory") from None

    if _existing_state(output_dir, names):
        _validate_material(executable, output_dir, names)
        return

    try:
        with tempfile.TemporaryDirectory(
            prefix=".consul-tls-", dir=output_dir
        ) as temporary_directory:
            stage = Path(temporary_directory)
            with _restrictive_umask():
                _generate_staged(executable, stage, names)
            _publish(stage, output_dir, names)
    except CertificateGenerationError:
        raise
    except (OSError, subprocess.SubprocessError):
        raise CertificateGenerationError(
            "Unable to generate Consul TLS material"
        ) from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate a private CA and TLS server certificate for Consul."
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        type=Path,
        help="directory where the Consul TLS files will be created",
    )
    arguments = parser.parse_args(argv)

    try:
        generate(arguments.output_dir)
    except CertificateGenerationError as exc:
        print(f"Consul certificate generation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
