"""Contract tests for explicit construction of an operational isolation target.

The identifiers below belong only to these fixtures; they are not names
proposed for the offline topology in either current Compose project.
"""

from pathlib import Path

import pytest

import scripts.mongo_network_isolation as isolation


def target_config(project_directory: Path, compose_file: Path, project="fixture-project"):
    return {
        "project": project,
        "project_directory": project_directory,
        "compose_file": compose_file,
        "mongo_service": "fixture_mongo",
        "mongo_volume": "fixture_mongo_data",
        "writer_network": "fixture_writers",
        "controller_network": "fixture_control",
        "offline_network": "fixture_offline",
        "external_network": "fixture_external",
        "writer_services": ("fixture_writer",),
        "writer_network_allowlist": {
            "fixture_writer": ("fixture_writers",),
        },
        "external_services": ("fixture_external_writer",),
        "controller_service": "fixture_controller",
        "offline_service": "fixture_offline_client",
        "probe_command": ("python", "/fixture/probe.py"),
        "persistent_probe_services": ("fixture_writer",),
        "mongo_auxiliary_volume_mounts": (),
        "compose_profiles": ("fixture-control-profile", "fixture-offline-profile"),
        "operation_timeout_seconds": 4,
    }


def compose_inventory(project, project_directory, compose_file):
    return {
        "project": project,
        "project_directory": project_directory,
        "compose_file": compose_file,
        "services": {
            "fixture_mongo",
            "fixture_writer",
            "fixture_external_writer",
            "fixture_controller",
            "fixture_offline_client",
        },
        "networks": {
        "fixture_writers",
        "fixture_app",
        "fixture_control",
            "fixture_offline",
            "fixture_external",
        },
        "volumes": {"fixture_mongo_data"},
    }


def build_target(config, inventory):
    builder = getattr(isolation, "build_isolation_target", None)
    assert callable(builder), (
        "scripts.mongo_network_isolation.build_isolation_target is not implemented"
    )
    return builder(config, compose_inventory=inventory)


def test_explicit_target_is_bound_to_selected_compose_project_and_adapter(tmp_path):
    compose_file = tmp_path / "alternate-compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    project = "fixture-alternate-project"
    config = target_config(tmp_path, compose_file, project)

    target = build_target(config, compose_inventory(project, tmp_path, compose_file))
    adapter = isolation.MongoNetworkIsolationAdapter(target, runner=object())
    command = adapter._compose("ps", "--quiet", target.mongo_service)

    assert isinstance(target, isolation.IsolationTarget)
    assert target.project == project
    assert target.project_directory == tmp_path.resolve()
    assert target.compose_file == compose_file.resolve()
    assert target.mongo_service == "fixture_mongo"
    assert target.mongo_volume == "fixture_mongo_data"
    assert target.writer_services == ("fixture_writer",)
    assert target.external_services == ("fixture_external_writer",)
    assert not hasattr(target, "safe_to_mutate")
    assert command[:8] == [
        "docker",
        "compose",
        "--project-directory",
        str(tmp_path.resolve()),
        "-p",
        project,
        "-f",
        str(compose_file.resolve()),
    ]
    assert command[8:12] == [
        "--profile",
        "fixture-control-profile",
        "--profile",
        "fixture-offline-profile",
    ]


@pytest.mark.parametrize(
    "missing",
    [
        "project",
        "project_directory",
        "compose_file",
        "mongo_service",
        "mongo_volume",
        "writer_network",
        "controller_network",
        "offline_network",
        "external_network",
        "writer_services",
        "writer_network_allowlist",
        "external_services",
        "controller_service",
        "offline_service",
        "probe_command",
        "persistent_probe_services",
        "mongo_auxiliary_volume_mounts",
        "compose_profiles",
        "operation_timeout_seconds",
    ],
)
def test_target_configuration_has_no_operationally_implicit_values(tmp_path, missing):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    del config[missing]

    with pytest.raises((KeyError, TypeError, ValueError)):
        build_target(
            config, compose_inventory("fixture-project", tmp_path, compose_file)
        )


@pytest.mark.parametrize(
    ("field", "wrong_name"),
    [
        ("mongo_service", "fixture_other_mongo"),
        ("writer_services", "fixture_other_writer"),
        ("external_services", "fixture_other_external_writer"),
        ("controller_service", "fixture_other_controller"),
        ("offline_service", "fixture_other_offline_client"),
        ("writer_network", "fixture_other_writers"),
        ("controller_network", "fixture_other_control"),
        ("offline_network", "fixture_other_offline"),
        ("external_network", "fixture_other_external"),
        ("mongo_volume", "fixture_other_mongo_data"),
    ],
)
def test_target_rejects_resources_absent_from_selected_compose(
    tmp_path, field, wrong_name
):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    config[field] = (wrong_name,) if field.endswith("_services") else wrong_name

    with pytest.raises((KeyError, TypeError, ValueError)):
        build_target(
            config, compose_inventory("fixture-project", tmp_path, compose_file)
        )


def test_target_rejects_inventory_for_a_different_compose_project(tmp_path):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file, "fixture-selected-project")

    with pytest.raises((KeyError, TypeError, ValueError)):
        build_target(
            config,
            compose_inventory("fixture-other-project", tmp_path, compose_file),
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("external_services", ("fixture_writer",), "disjoint"),
        ("persistent_probe_services", (), "established-session"),
    ],
)
def test_target_reuses_isolationtarget_writer_inventory_guarantees(
    tmp_path, field, value, message
):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    config[field] = value

    with pytest.raises(ValueError, match=message):
        build_target(
            config, compose_inventory("fixture-project", tmp_path, compose_file)
        )


def test_incomplete_compose_inventory_fails_closed(tmp_path):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    inventory = compose_inventory("fixture-project", tmp_path, compose_file)
    del inventory["networks"]

    with pytest.raises((KeyError, TypeError, ValueError)):
        build_target(target_config(tmp_path, compose_file), inventory)


def test_target_accepts_only_explicit_per_writer_network_allowlists(tmp_path):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    config["writer_network_allowlist"] = {
        "fixture_writer": ("fixture_writers", "fixture_app"),
    }

    target = build_target(
        config, compose_inventory("fixture-project", tmp_path, compose_file)
    )

    assert dict(target.writer_network_allowlist) == {
        "fixture_writer": ("fixture_writers", "fixture_app")
    }


@pytest.mark.parametrize(
    "allowlist",
    [
        {},
        {"fixture_writer": ("fixture_writers", "unlisted_network")},
        {
            "fixture_writer": ("fixture_writers",),
            "unlisted_writer": ("fixture_writers",),
        },
        {"fixture_writer": ("fixture_writers", "fixture_offline")},
    ],
)
def test_target_rejects_incomplete_or_unsafe_writer_network_allowlists(
    tmp_path, allowlist
):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    config = target_config(tmp_path, compose_file)
    config["writer_network_allowlist"] = allowlist

    with pytest.raises((KeyError, TypeError, ValueError)):
        build_target(
            config, compose_inventory("fixture-project", tmp_path, compose_file)
        )


def test_unavailable_compose_file_fails_closed_before_adapter_construction(tmp_path):
    missing_compose = tmp_path / "missing-compose.yml"

    with pytest.raises((FileNotFoundError, ValueError)):
        build_target(
            target_config(tmp_path, missing_compose),
            compose_inventory("fixture-project", tmp_path, missing_compose),
        )


@pytest.mark.parametrize("path_field", ["project_directory", "compose_file"])
def test_target_rejects_inventory_from_another_compose_path(tmp_path, path_field):
    compose_file = tmp_path / "compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    other_directory = tmp_path / "other"
    other_directory.mkdir()
    other_compose = other_directory / "compose.yml"
    other_compose.write_text("services: {}\n", encoding="utf-8")
    inventory = compose_inventory("fixture-project", tmp_path, compose_file)
    inventory[path_field] = (
        other_directory if path_field == "project_directory" else other_compose
    )

    with pytest.raises(ValueError, match="does not match selected"):
        build_target(target_config(tmp_path, compose_file), inventory)
