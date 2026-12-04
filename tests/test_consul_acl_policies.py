"""Semantic least-privilege contracts for Consul runtime ACL policies."""

import re
from pathlib import Path

import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SERVER_CONFIG = REPOSITORY_ROOT / "consul" / "server.hcl"
ARCHITECTURE = REPOSITORY_ROOT / "docs" / "ARQUITECTURA_TECNICA.md"
POLICY_PATHS = {
    "agent": REPOSITORY_ROOT / "consul" / "policies" / "consul-agent.hcl",
    "ms2": REPOSITORY_ROOT / "consul" / "policies" / "ms2-registration.hcl",
    "traefik": REPOSITORY_ROOT / "consul" / "policies" / "traefik-catalog-read.hcl",
}
pytestmark = [pytest.mark.local, pytest.mark.security]


def _without_comments(source: str) -> str:
    """Strip HCL comments without interpreting comment markers inside strings."""
    output = []
    index = 0
    in_string = False
    escaped = False

    while index < len(source):
        character = source[index]
        following = source[index + 1] if index + 1 < len(source) else ""
        if in_string:
            output.append(character)
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            index += 1
        elif character == '"':
            in_string = True
            output.append(character)
            index += 1
        elif character == "#" or (character == "/" and following == "/"):
            while index < len(source) and source[index] not in "\r\n":
                index += 1
        elif character == "/" and following == "*":
            index += 2
            while index < len(source) and source[index : index + 2] != "*/":
                if source[index] in "\r\n":
                    output.append(source[index])
                index += 1
            index = min(index + 2, len(source))
        else:
            output.append(character)
            index += 1

    return "".join(output)


def _read_source(path: Path) -> str:
    assert path.is_file(), (
        f"Expected Consul ACL policy is not implemented: "
        f"{path.relative_to(REPOSITORY_ROOT)}"
    )
    return _without_comments(path.read_text(encoding="utf-8"))


def _depth_before(source: str, end: int) -> int:
    depth = 0
    in_string = False
    escaped = False
    for character in source[:end]:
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
    return depth


def _block_end(source: str, opening: int) -> int:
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
        elif character == '"':
            in_string = True
        elif character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return index
    pytest.fail("Unclosed ACL policy stanza")


def _policy_rules(path: Path) -> list[tuple[str, str, str]]:
    source = _read_source(path)
    rules = []
    block_pattern = re.compile(
        r'(?m)^\s*([A-Za-z_][\w]*)\s+"([^"]*)"\s*\{'
    )

    for match in block_pattern.finditer(source):
        if _depth_before(source, match.start()) != 0:
            continue
        opening = source.find("{", match.start(), match.end())
        closing = _block_end(source, opening)
        body = source[opening + 1 : closing]
        assert "{" not in body and "}" not in body, (
            f"Nested ACL rules are not supported in {path.name}"
        )
        assignments = re.findall(
            r'(?m)^\s*([A-Za-z_][\w]*)\s*=\s*"([^"]*)"\s*$',
            body,
        )
        assert len(assignments) == 1 and assignments[0][0] == "policy", (
            f"Each ACL stanza in {path.name} must define only its policy"
        )
        rules.append((match.group(1), match.group(2), assignments[0][1]))

    return rules


def _assert_exact_rules(path: Path, expected: set[tuple[str, str, str]]) -> None:
    actual = _policy_rules(path)
    assert len(actual) == len(expected), f"Unexpected duplicate or missing rule in {path.name}"
    assert set(actual) == expected


def _node_name() -> str:
    source = _read_source(SERVER_CONFIG)
    match = re.search(r'(?m)^\s*node_name\s*=\s*"([^"]+)"', source)
    assert match is not None, "Consul server node_name is not configured"
    return match.group(1)


def _ms2_service_name() -> str:
    source = _read_source(ARCHITECTURE)
    match = re.search(r"(?m)^\|\s*([A-Za-z0-9_-]+)\s+\(MS2\)\s*\|", source)
    assert match is not None, "The architecture does not define the MS2 service name"
    return match.group(1)


def test_consul_agent_policy_can_write_only_its_own_node():
    node_name = _node_name()

    _assert_exact_rules(POLICY_PATHS["agent"], {
        ("node", node_name, "write"),
    })


def test_ms2_policy_can_reconcile_own_agent_and_write_only_its_service():
    node_name = _node_name()
    service_name = _ms2_service_name()

    _assert_exact_rules(POLICY_PATHS["ms2"], {
        ("agent", node_name, "read"),
        ("node", node_name, "read"),
        ("service", service_name, "write"),
    })


def test_traefik_policy_reads_only_the_consul_node_and_ms2_service():
    node_name = _node_name()
    service_name = _ms2_service_name()

    _assert_exact_rules(POLICY_PATHS["traefik"], {
        ("node", node_name, "read"),
        ("service", service_name, "read"),
    })


@pytest.mark.parametrize("identity", ("agent", "ms2", "traefik"))
def test_runtime_policies_have_no_secrets_admin_or_unrelated_capabilities(identity):
    source = _read_source(POLICY_PATHS[identity])
    rules = _policy_rules(POLICY_PATHS[identity])

    assert not re.search(r"\b(?:tokens|acl)\s*\{", source)
    assert not re.search(r"\b(?:token|secret|password)\w*\s*=", source, re.I)
    assert all(kind in {"agent", "node", "service"} for kind, _, _ in rules)
    assert all(name != "*" for _, name, _ in rules)
    assert not re.search(r"\b(?:key|key_prefix|acl|operator|event|query)\s", source)
