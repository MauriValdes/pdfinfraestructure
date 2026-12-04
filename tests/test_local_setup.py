import json
from pathlib import Path

import pytest

from scripts.local_setup import _acl_credential_dir, generate_environment


def test_generate_environment_writes_new_distinct_credentials(tmp_path: Path):
    example = tmp_path / ".env.example"
    example.write_text(
        "MONGO_INITDB_ROOT_USERNAME=CAMBIAR_USUARIO_ROOT\n"
        "MONGO_INITDB_ROOT_PASSWORD=CAMBIAR_PASSWORD_ROOT\n"
        "INTEGRATION_MONGO_ROOT_USERNAME=CAMBIAR_USUARIO_ROOT_ASYNC\n"
        "INTEGRATION_MONGO_ROOT_PASSWORD=CAMBIAR_PASSWORD_ROOT_ASYNC\n"
        "INTEGRATION_MONGO_APP_PASSWORD=CAMBIAR_PASSWORD_ASYNC_APP\n"
        "MONGO_URL=mongodb://pdf_ms3_app:CAMBIAR_PASSWORD_APP@localhost:27018/pdf_database_dev?authSource=pdf_database_dev\n"
        "MONGO_URL_DOCKER=mongodb://pdf_ms3_app:CAMBIAR_PASSWORD_APP@db:27017/pdf_database_dev?authSource=pdf_database_dev&appName=pdfcrudservice\n"
        "MONGO_WORKER_URL_DOCKER=mongodb://pdf_ms3_app:CAMBIAR_PASSWORD_APP@db:27017/pdf_database_dev?authSource=pdf_database_dev&appName=pdf-worker\n"
        "MONGO_TEST_URL=mongodb://pdf_ms3_test:CAMBIAR_PASSWORD_TEST@localhost:27018/pdf_database_test?authSource=pdf_database_test\n"
        "MONGO_TEST_URL_DOCKER=mongodb://pdf_ms3_test:CAMBIAR_PASSWORD_TEST@db:27017/pdf_database_test?authSource=pdf_database_test\n"
        "MONGO_INSPECTOR_URL_DOCKER=mongodb://pdf_mongo_inspector:CAMBIAR_PASSWORD_INSPECTOR@db:27017/admin?authSource=admin\n"
        "PROVISION_MONGO_ROLE_MATRIX_JSON=\nPROVISION_MONGO_CONFIG_JSON=\nPROVISION_MONGO_PASSWORDS_JSON=\n"
        "CONSUL_TLS_HOST_DIR=./.secrets/consul/tls\n"
        "CONSUL_TLS_GID=1000\n"
        "LOCAL_SETUP_UID=1000\nLOCAL_SETUP_GID=1000\n"
        "CONSUL_MS2_TOKEN=\nCONSUL_TRAEFIK_TOKEN=\n"
        "COMPOSE_PROJECT_NAME=pdfinfra-local\nTRAEFIK_PUBLIC_HOST_PORT=18080\n",
        encoding="utf-8",
    )
    role_matrix = tmp_path / "roles.json"
    role_matrix.write_text(
        json.dumps(
            {
                "version": 1,
                "identities": {
                    name: {"users": [user]}
                    for name, user in (
                        ("application", "pdf_ms3_app"),
                        ("async_processing", "pdf_async_processing"),
                        ("backup", "pdf_mongo_backup"),
                        ("restore", "pdf_mongo_restore"),
                        ("restore_validation", "pdf_mongo_restore_validation"),
                        ("inspector", "pdf_mongo_inspector"),
                        ("testing", "pdf_ms3_test"),
                    )
                },
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / ".env"

    generate_environment(example, role_matrix, output)

    values = dict(
        line.split("=", 1)
        for line in output.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    passwords = json.loads(values["PROVISION_MONGO_PASSWORDS_JSON"])
    assert len(passwords) == 7
    assert len(set(passwords.values())) == 7
    assert all(len(value) >= 32 for value in passwords.values())
    assert "CAMBIAR_PASSWORD_ROOT" not in values["MONGO_INITDB_ROOT_PASSWORD"]
    assert values["MONGO_INITDB_ROOT_PASSWORD"] != values["INTEGRATION_MONGO_ROOT_PASSWORD"]
    assert values["PROVISION_MONGO_CONFIG_JSON"]
    assert json.loads(values["PROVISION_MONGO_ROLE_MATRIX_JSON"]) == json.loads(
        role_matrix.read_text(encoding="utf-8")
    )


def test_generate_environment_never_overwrites_existing_env(tmp_path: Path):
    example = tmp_path / ".env.example"
    example.write_text("placeholder", encoding="utf-8")
    matrix = tmp_path / "roles.json"
    matrix.write_text("{}", encoding="utf-8")
    output = tmp_path / ".env"
    output.write_text("operator-owned", encoding="utf-8")

    with pytest.raises(FileExistsError):
        generate_environment(example, matrix, output)

    assert output.read_text(encoding="utf-8") == "operator-owned"


def test_consul_admin_credentials_are_isolated_by_compose_project():
    first = _acl_credential_dir("stage7-repro-a")
    second = _acl_credential_dir("stage7-repro-b")

    assert first.parent == second.parent
    assert first != second
    with pytest.raises(ValueError):
        _acl_credential_dir("../other-project")
