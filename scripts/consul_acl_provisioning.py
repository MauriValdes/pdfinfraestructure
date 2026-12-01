"""Provision the three least-privilege Consul runtime ACL identities."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import tempfile
import uuid

import httpx

from scripts.consul_admin_bootstrap import ConsulAdminCredential


_POLICY_PATH = "/v1/acl/policy"
_TOKEN_PATH = "/v1/acl/token"
_TOKEN_SELF_PATH = "/v1/acl/token/self"
_AGENT_TOKEN_PATH = "/v1/agent/token/agent"
_IDENTITIES = (
    ("agent", "consul-agent", "consul-agent.hcl", "consul-agent.token"),
    ("ms2", "ms2-registration", "ms2-registration.hcl", "ms2-registration.token"),
    (
        "traefik",
        "traefik-catalog-read",
        "traefik-catalog-read.hcl",
        "traefik-catalog-read.token",
    ),
)


class ConsulProvisioningError(Exception):
    """Sanitized error for an incomplete or inconsistent ACL provisioning run."""


@dataclass(frozen=True)
class ConsulRuntimeCredentials:
    """Runtime SecretIDs, excluded from repr to avoid accidental disclosure."""

    agent_token: str = field(repr=False)
    ms2_token: str = field(repr=False)
    traefik_token: str = field(repr=False)

    def __repr__(self) -> str:
        return (
            "ConsulRuntimeCredentials(agent_token=<redacted>, "
            "ms2_token=<redacted>, traefik_token=<redacted>)"
        )


class ConsulACLProvisioner:
    """Create or verify policies and persist their isolated runtime tokens."""

    def __init__(
        self,
        *,
        consul_url: str,
        ca_file: str | os.PathLike[str],
        admin_credential: ConsulAdminCredential,
        credential_dir: str | os.PathLike[str],
        policy_dir: str | os.PathLike[str],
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
        if not isinstance(admin_credential, ConsulAdminCredential):
            raise ValueError("A credential from Consul ACL bootstrap is required")

        self._admin_secret = admin_credential.secret_id
        self._credential_dir = Path(credential_dir)
        self._policy_dir = Path(policy_dir)
        try:
            self._client = httpx.Client(
                base_url=consul_url.rstrip("/"),
                verify=os.fspath(ca_file),
                timeout=timeout,
                transport=transport,
                follow_redirects=False,
            )
        except (httpx.HTTPError, OSError, ValueError):
            raise ConsulProvisioningError(
                "Unable to configure secure Consul client"
            ) from None
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self._client.close()
            self._closed = True

    def __enter__(self) -> ConsulACLProvisioner:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def provision(self) -> ConsulRuntimeCredentials:
        policy_ids: dict[str, str] = {}
        runtime_tokens: dict[str, str] = {}
        policy_data: dict[str, tuple[str, str, str]] = {}

        for identity, policy_name, filename, token_filename in _IDENTITIES:
            rules = self._load_rules(filename)
            policy_ids[policy_name] = self._ensure_policy(policy_name, rules)
            policy_data[identity] = (policy_name, token_filename, rules)

        # Validate every persisted identity before creating any missing token.
        # A mismatch must not leave the cluster partially changed by this run.
        for identity, (policy_name, token_filename, _) in policy_data.items():
            token_path = self._credential_dir / token_filename
            existing = self._read_token(token_path)
            if existing is None:
                continue
            if not self._token_matches_policy(
                existing,
                policy_name,
                policy_ids[policy_name],
            ):
                raise ConsulProvisioningError(
                    f"Stored {identity} identity is invalid or has unexpected "
                    "permissions; provisioning stopped"
                ) from None
            runtime_tokens[identity] = existing

        for identity, (policy_name, token_filename, _) in policy_data.items():
            if identity not in runtime_tokens:
                runtime_tokens[identity] = self._create_token(
                    identity,
                    policy_name,
                    policy_ids[policy_name],
                    self._credential_dir / token_filename,
                )

        self._set_agent_token(runtime_tokens["agent"])
        return ConsulRuntimeCredentials(
            agent_token=runtime_tokens["agent"],
            ms2_token=runtime_tokens["ms2"],
            traefik_token=runtime_tokens["traefik"],
        )

    def _load_rules(self, filename: str) -> str:
        try:
            rules = (self._policy_dir / filename).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            raise ConsulProvisioningError(
                "Unable to read a required Consul ACL policy"
            ) from None
        if not rules:
            raise ConsulProvisioningError("A required Consul ACL policy is empty")
        return rules

    def _ensure_policy(self, name: str, rules: str) -> str:
        try:
            response = self._client.get(
                f"{_POLICY_PATH}/name/{name}",
                headers=self._admin_headers(),
            )
        except (httpx.HTTPError, OSError):
            raise ConsulProvisioningError(
                "Unable to verify a Consul ACL policy"
            ) from None

        if response.status_code == 404:
            try:
                response = self._client.put(
                    _POLICY_PATH,
                    headers=self._admin_headers(),
                    json={
                        "Name": name,
                        "Description": f"Runtime least-privilege policy for {name}",
                        "Rules": rules,
                    },
                )
            except (httpx.HTTPError, OSError):
                raise ConsulProvisioningError(
                    "Unable to create a Consul ACL policy"
                ) from None
            if not response.is_success:
                raise ConsulProvisioningError(
                    "Consul rejected ACL policy creation"
                ) from None

        try:
            policy = response.json()
        except (ValueError, TypeError):
            raise ConsulProvisioningError(
                "Consul returned an invalid ACL policy response"
            ) from None
        if (
            not isinstance(policy, dict)
            or policy.get("Name") != name
            or policy.get("Rules", "").strip() != rules
            or not isinstance(policy.get("ID"), str)
            or not policy["ID"]
        ):
            raise ConsulProvisioningError(
                "Consul ACL policy does not match the required policy; "
                "provisioning stopped"
            )
        return policy["ID"]

    def _create_token(
        self,
        identity: str,
        policy_name: str,
        policy_id: str,
        credential_path: Path,
    ) -> str:
        candidate = str(uuid.uuid4())
        self._persist_token(credential_path, candidate)
        try:
            response = self._client.put(
                _TOKEN_PATH,
                headers=self._admin_headers(),
                json={
                    "Description": f"Runtime identity for {identity}",
                    "SecretID": candidate,
                    "Policies": [{"ID": policy_id}],
                },
            )
        except (httpx.HTTPError, OSError):
            if self._token_matches_policy(candidate, policy_name, policy_id):
                return candidate
            raise ConsulProvisioningError(
                f"Creation result for {identity} is uncertain; its credential "
                "was retained for operator-led recovery"
            ) from None

        if not response.is_success:
            raise ConsulProvisioningError(
                f"Consul rejected creation of the {identity} runtime identity"
            ) from None
        try:
            token = response.json()
        except (ValueError, TypeError):
            raise ConsulProvisioningError(
                f"Consul returned an invalid {identity} token response"
            ) from None
        if not self._token_payload_matches(token, candidate, policy_name, policy_id):
            raise ConsulProvisioningError(
                f"Created {identity} identity does not have exactly its required "
                "policy; provisioning stopped"
            )
        return candidate

    def _token_matches_policy(
        self, secret_id: str, policy_name: str, policy_id: str
    ) -> bool:
        try:
            response = self._client.get(
                _TOKEN_SELF_PATH,
                headers={"X-Consul-Token": secret_id},
            )
        except (httpx.HTTPError, OSError):
            return False
        if not response.is_success:
            return False
        try:
            payload = response.json()
        except (ValueError, TypeError):
            return False
        return self._token_payload_matches(
            payload,
            secret_id,
            policy_name,
            policy_id,
        )

    @staticmethod
    def _token_payload_matches(
        payload: object,
        secret_id: str,
        policy_name: str,
        policy_id: str,
    ) -> bool:
        if not isinstance(payload, dict):
            return False
        if payload.get("SecretID") != secret_id:
            return False
        policies = payload.get("Policies")
        return (
            isinstance(policies, list)
            and len(policies) == 1
            and isinstance(policies[0], dict)
            and policies[0].get("ID") == policy_id
            and policies[0].get("Name") == policy_name
        )

    def _set_agent_token(self, token: str) -> None:
        try:
            response = self._client.put(
                _AGENT_TOKEN_PATH,
                headers=self._admin_headers(),
                json={"Token": token},
            )
        except (httpx.HTTPError, OSError):
            raise ConsulProvisioningError(
                "Unable to configure the Consul agent runtime token"
            ) from None
        if not response.is_success:
            raise ConsulProvisioningError(
                "Consul rejected the agent runtime token configuration"
            ) from None

    def _admin_headers(self) -> dict[str, str]:
        return {"X-Consul-Token": self._admin_secret}

    @staticmethod
    def _read_token(path: Path) -> str | None:
        try:
            value = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError):
            raise ConsulProvisioningError(
                "Unable to read a stored Consul runtime credential"
            ) from None
        if not value:
            raise ConsulProvisioningError(
                "A stored Consul runtime credential is empty"
            )
        return value

    @staticmethod
    def _persist_token(path: Path, secret_id: str) -> None:
        temporary_path: Path | None = None
        descriptor: int | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{path.name}.",
                dir=path.parent,
            )
            temporary_path = Path(temporary_name)
            if os.name == "posix":
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                descriptor = None
                stream.write(secret_id + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary_path, path)
            temporary_path.unlink()
            temporary_path = None
            if os.name == "posix":
                directory_fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        except FileExistsError:
            raise ConsulProvisioningError(
                "A runtime credential appeared concurrently; refusing to overwrite it"
            ) from None
        except OSError:
            raise ConsulProvisioningError(
                "Unable to securely persist a Consul runtime credential"
            ) from None
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass
