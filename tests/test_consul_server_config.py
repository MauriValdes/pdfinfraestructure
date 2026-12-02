"""Semantic contract tests for the production Consul server configuration."""

import re
from pathlib import Path

import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
CONSUL_SERVER_CONFIG = REPOSITORY_ROOT / "consul" / "server.hcl"


def _source() -> str:
    assert CONSUL_SERVER_CONFIG.is_file(), (
        "Production Consul server configuration is not present at "
        f"{CONSUL_SERVER_CONFIG.relative_to(REPOSITORY_ROOT)}"
    )
    return _without_comments(CONSUL_SERVER_CONFIG.read_text(encoding="utf-8"))


def _without_comments(source: str) -> str:
    """Remove HCL comments while preserving strings and line boundaries."""
    result = []
    index = 0
    in_string = False
    escaped = False

    while index < len(source):
        character = source[index]
        following = source[index + 1] if index + 1 < len(source) else ""

        if in_string:
            result.append(character)
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            index += 1
            continue

        if character == '"':
            in_string = True
            result.append(character)
            index += 1
        elif character == "#" or (character == "/" and following == "/"):
            while index < len(source) and source[index] not in "\r\n":
                index += 1
        elif character == "/" and following == "*":
            index += 2
            while index < len(source) and source[index : index + 2] != "*/":
                if source[index] in "\r\n":
                    result.append(source[index])
                index += 1
            index = min(index + 2, len(source))
        else:
            result.append(character)
            index += 1

    return "".join(result)


def _block(source: str, name: str) -> str:
    """Return one HCL block body, ignoring braces inside quoted strings."""
    match = re.search(rf"\b{re.escape(name)}\s*\{{", source)
    assert match is not None, f"Missing HCL block: {name}"

    opening = source.find("{", match.start())
    depth = 1
    in_string = False
    escaped = False

    for index in range(opening + 1, len(source)):
        character = source[index]
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue

        if character == '"':
            in_string = True
        elif character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return source[opening + 1 : index]

    pytest.fail(f"Unclosed HCL block: {name}")


def _assignments(source: str) -> dict[str, str]:
    """Read simple HCL assignments without depending on their order/spacing."""
    return {
        key: value.strip().strip('"')
        for key, value in re.findall(
            r"(?m)^\s*([A-Za-z_][\w-]*)\s*=\s*([^#\r\n]+)", source
        )
    }


def _root_assignments() -> dict[str, str]:
    source = _source()
    root_lines = []
    depth = 0

    for line in source.splitlines():
        if depth == 0:
            root_lines.append(line)

        in_string = False
        escaped = False
        for character in line:
            if in_string:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == '"':
                    in_string = False
            elif character == '"':
                in_string = True
            elif character == "{":
                depth += 1
            elif character == "}":
                depth -= 1

    return _assignments("\n".join(root_lines))


def test_consul_runs_as_a_single_normal_mode_server():
    config = _root_assignments()

    assert config.get("server", "").lower() == "true"
    assert config.get("bootstrap_expect") == "1"
    assert config.get("dev", "false").lower() != "true"


def test_consul_node_and_datacenter_have_stable_explicit_identities():
    config = _root_assignments()

    for key in ("node_name", "datacenter"):
        value = config.get(key, "")
        assert value
        assert "${" not in value


def test_consul_uses_the_persistent_data_directory():
    assert _root_assignments().get("data_dir") == "/consul/data"


def test_consul_api_exposes_only_the_contractual_https_listener():
    ports = _assignments(_block(_source(), "ports"))

    assert ports.get("https") == "8501"
    assert ports.get("http") == "-1"
    assert set(ports) <= {"http", "https"}


def test_consul_tls_has_ca_certificate_and_private_key_configuration():
    tls = _assignments(_block(_source(), "tls"))

    for key in ("ca_file", "cert_file", "key_file"):
        assert tls.get(key)
    assert tls.get("verify_outgoing", "").lower() == "true"
    assert tls.get("verify_incoming", "").lower() == "false"


def test_consul_acl_is_enabled_and_defaults_to_deny():
    acl = _assignments(_block(_source(), "acl"))

    assert acl.get("enabled", "").lower() == "true"
    assert acl.get("default_policy", "").lower() == "deny"
    assert acl.get("enable_token_persistence", "").lower() == "true"


def test_consul_configuration_contains_no_hardcoded_acl_tokens():
    source = _source()
    assignments = _assignments(source)
    credential_fields = {
        "master",
        "agent",
        "default",
        "replication",
        "initial_management",
    }

    assert not re.search(r"\btokens\s*\{", source)
    assert not any(
        key.lower() in credential_fields
        or (
            "token" in key.lower()
            and key.lower() != "enable_token_persistence"
        )
        for key in assignments
    )


def test_consul_configuration_omits_unnecessary_or_experimental_interfaces():
    source = _source()
    config = _root_assignments()

    assert config.get("dev", "false").lower() != "true"
    assert config.get("ui", "false").lower() != "true"
    assert set(_assignments(_block(source, "ports"))) <= {"http", "https"}
