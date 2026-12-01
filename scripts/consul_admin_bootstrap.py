"""Safely bootstrap Consul ACLs and retain the initial administrative SecretID."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import secrets
import tempfile

import httpx


_ADMIN_POLICY = "global-management"
_BOOTSTRAP_PATH = "/v1/acl/bootstrap"
_SELF_PATH = "/v1/acl/token/self"


class ConsulBootstrapError(Exception):
    """Sanitized error raised when the Consul ACL bootstrap cannot be completed."""


@dataclass(frozen=True)
class ConsulAdminCredential:
    """Administrative token value, intentionally omitted from representations."""

    secret_id: str = field(repr=False)

    def __repr__(self) -> str:
        return "ConsulAdminCredential(secret_id=<redacted>)"


class ConsulACLBootstrapper:
    """Bootstrap Consul ACLs with an atomically persisted recovery credential.

    The caller owns neither the injected transport nor the client: ``close`` always
    closes the HTTP client and therefore releases its associated resources.
    """

    def __init__(
        self,
        *,
        consul_url: str,
        ca_file: str | os.PathLike[str],
        credential_file: str | os.PathLike[str],
        timeout: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        try:
            endpoint = httpx.URL(consul_url)
        except (TypeError, ValueError):
            raise ValueError("Consul endpoint must use HTTPS") from None
        if (
            endpoint.scheme != "https"
            or not endpoint.host
            or endpoint.username
            or endpoint.password
            or endpoint.query
            or endpoint.fragment
            or endpoint.path not in ("", "/")
        ):
            raise ValueError("Consul endpoint must use HTTPS")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Consul timeout must be positive and finite")
        if not ca_file:
            raise ValueError("A Consul CA file is required")

        self._credential_file = Path(credential_file)
        try:
            self._client = httpx.Client(
                base_url=consul_url.rstrip("/"),
                verify=os.fspath(ca_file),
                timeout=timeout,
                transport=transport,
                follow_redirects=False,
            )
        except (httpx.HTTPError, OSError, ValueError):
            raise ConsulBootstrapError("Unable to configure secure Consul client") from None
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self._client.close()
            self._closed = True

    def __enter__(self) -> ConsulACLBootstrapper:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def ensure_bootstrapped(self) -> ConsulAdminCredential:
        existing = self._read_credential()
        if existing is not None:
            if self._is_admin(existing):
                return ConsulAdminCredential(existing)
            raise ConsulBootstrapError(
                "Stored Consul credential is not a valid administrator; "
                "operator intervention is required"
            ) from None

        candidate = secrets.token_urlsafe(32)
        self._persist_credential(candidate)

        try:
            response = self._client.put(
                _BOOTSTRAP_PATH,
                json={"BootstrapSecret": candidate},
            )
        except (httpx.HTTPError, OSError):
            # Any transport error can occur after Consul processed the request.
            # Verify the persisted candidate, but never retry bootstrap blindly.
            if self._is_admin(candidate):
                return ConsulAdminCredential(candidate)
            raise ConsulBootstrapError(
                "Consul bootstrap outcome is unknown; the recovery credential "
                "was retained. Verify Consul state or request operator intervention"
            ) from None

        if 300 <= response.status_code < 400:
            raise ConsulBootstrapError(
                "Consul bootstrap redirected; redirect was refused and the "
                "recovery credential was retained"
            ) from None

        if response.is_success:
            try:
                payload = response.json()
            except (ValueError, TypeError):
                payload = {}
            returned_secret = payload.get("SecretID") if isinstance(payload, dict) else None
            if returned_secret not in (None, candidate):
                raise ConsulBootstrapError(
                    "Consul returned an unexpected bootstrap credential; "
                    "the recovery credential was retained"
                ) from None
            return ConsulAdminCredential(candidate)

        # An explicit refusal is not treated as a successful bootstrap. The
        # candidate remains for server/transport failures that may be ambiguous.
        # A definitive client refusal (including already-bootstrapped) means
        # Consul did not accept this candidate, so remove only our exact value.
        if 400 <= response.status_code < 500:
            self._remove_candidate(candidate)
        raise ConsulBootstrapError(
            "Consul is already bootstrapped or rejected bootstrap; no valid "
            "administrative credential is available. Operator intervention "
            "is required"
        ) from None

    def _remove_candidate(self, candidate: str) -> None:
        try:
            if self._credential_file.read_text(encoding="utf-8").strip() == candidate:
                self._credential_file.unlink()
        except (OSError, UnicodeError):
            # Do not replace the primary sanitized bootstrap failure with a
            # cleanup detail, and never remove a different credential.
            pass

    def _read_credential(self) -> str | None:
        try:
            value = self._credential_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError):
            raise ConsulBootstrapError(
                "Unable to read the stored Consul credential"
            ) from None
        if not value:
            raise ConsulBootstrapError(
                "Stored Consul credential is empty; operator intervention is required"
            ) from None
        return value

    def _persist_credential(self, secret_id: str) -> None:
        parent = self._credential_file.parent
        temporary_path: Path | None = None
        try:
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # mkstemp creates a private file exclusively; the later hard link
            # publishes the completed file without replacing a destination.
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{self._credential_file.name}.",
                dir=parent,
            )
            temporary_path = Path(temporary_name)
            if os.name == "posix":
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(secret_id + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            # link() is an atomic no-clobber publish: unlike replace(), it
            # cannot overwrite a credential another process created meanwhile.
            os.link(temporary_path, self._credential_file)
            temporary_path.unlink()
            temporary_path = None
            if os.name == "posix":
                directory_fd = os.open(parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        except ConsulBootstrapError:
            raise
        except OSError:
            raise ConsulBootstrapError(
                "Unable to securely persist the Consul recovery credential"
            ) from None
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _is_admin(self, secret_id: str) -> bool:
        try:
            response = self._client.get(
                _SELF_PATH,
                headers={"X-Consul-Token": secret_id},
            )
        except (httpx.HTTPError, OSError):
            return False

        if not response.is_success:
            return False
        if 300 <= response.status_code < 400:
            return False
        try:
            payload = response.json()
        except (ValueError, TypeError):
            return False
        if not isinstance(payload, dict):
            return False

        # Consul returns token fields at the top level; accept a nested Token
        # object as well for compatible API response shapes.
        token = payload.get("Token", payload)
        if not isinstance(token, dict):
            return False
        policies = token.get("Policies", token.get("policies", []))
        if not isinstance(policies, list):
            return False
        return any(
            isinstance(policy, dict)
            and policy.get("Name", policy.get("name")) == _ADMIN_POLICY
            for policy in policies
        )
