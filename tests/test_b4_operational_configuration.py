from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENV_EXAMPLE = ROOT / ".env.example"
ASYNC_COMPOSE = ROOT / "docker-compose.async-processing.yml"
README = ROOT / "README.md"
ROLES = ROOT / "tests" / "mongo_privileges" / "roles.json"


def test_env_example_covers_explicit_offline_and_backup_runtime_contracts():
    source = ENV_EXAMPLE.read_text(encoding="utf-8")
    expected = {
        "STAGE6_OFFLINE_ENABLED=false",
        "STAGE6_DATABASE_NAME=pdf_database_dev",
        "STAGE6_COLLECTION_NAME=processed_pdfs",
        "STAGE6_INSPECTOR_USERNAME=pdf_mongo_inspector",
        "STAGE6_RESTORE_VALIDATION_USERNAME=pdf_mongo_restore_validation",
        "STAGE6_BACKUP_ENABLED=false",
        "STAGE6_RESTORE_ENABLED=false",
        "STAGE6_ADAPTER_MONGO_SERVICE=db",
        "STAGE6_ADAPTER_CONTROLLER_NETWORK=mongo_control",
        "STAGE6_ADAPTER_OFFLINE_NETWORK=mongo_offline",
        "STAGE6_RESTORE_ALLOWED_DATABASES=stage6_restore",
        "STAGE6_RESTORE_VALIDATION_BATCH_SIZE=32",
    }
    assert all(entry in source for entry in expected), expected - set(source.splitlines())
    for key in (
        "STAGE6_LOCK_PATH_PRIVATE",
        "STAGE6_LOCK_PATH_PERSISTENT",
        "STAGE6_LOCK_PATH_SHARED",
        "STAGE6_JOURNAL_PATH_PRIVATE",
        "STAGE6_JOURNAL_PATH_PERSISTENT",
        "STAGE6_JOURNAL_PATH_SHARED",
    ):
        assert f"{key}=" in source
    assert "retains seven valid copies" in source
    assert (
        "STAGE6_BACKUP_JOURNAL_PATH=./.secrets/stage6/shared/offline.jsonl"
        in source
    )
    assert "CAMBIAR" not in "\n".join(
        line for line in source.splitlines() if "PASSWORD=" in line
    ) or "CAMBIAR_PASSWORD" in source
    assert "STAGE6_INSPECTOR_PASSWORD=" not in source
    assert (
        "STAGE6_RESTORE_VALIDATION_PASSWORD=CAMBIAR_PASSWORD_RESTORE_VALIDATION"
        in source
    )


def test_async_compose_runtime_uses_database_scoped_identity_not_bootstrap_root():
    source = ASYNC_COMPOSE.read_text(encoding="utf-8")
    import re

    def service(name):
        match = re.search(
            rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:|\Z)",
            source,
        )
        assert match
        return match.group(1)

    crud = service("crud-service")
    worker = service("worker")
    for service in (crud, worker):
        assert "INTEGRATION_MONGO_ROOT_USERNAME" not in service
        assert "INTEGRATION_MONGO_ROOT_PASSWORD" not in service
        assert "INTEGRATION_MONGO_APP_USERNAME" in service
        assert "INTEGRATION_MONGO_APP_PASSWORD" in service
        assert "authSource=pdf_async_processing" in service
    assert "INTEGRATION_MONGO_APP_USERNAME=pdf_async_processing" in (
        ENV_EXAMPLE.read_text(encoding="utf-8")
    )


def test_privilege_matrix_separates_async_inspector_and_restore_validation():
    import json

    matrix = json.loads(ROLES.read_text(encoding="utf-8"))
    identities = matrix["identities"]
    inspector = identities["inspector"]
    assert inspector["privileges"] == [
        {"resource": {"cluster": True}, "actions": ["inprog"]}
    ]
    assert identities["async_processing"]["databases"] == ["pdf_async_processing"]
    assert identities["restore_validation"]["users"] != identities["restore"]["users"]
    assert all(
        set(privilege["actions"]) <= {"find", "listCollections", "listIndexes"}
        for privilege in identities["restore_validation"]["privileges"]
    )


def test_external_runtime_procedure_uses_ms3_locked_dependencies_without_copying_them():
    source = README.read_text(encoding="utf-8")
    assert "uv sync --locked" in source
    assert "pdfcrudservice" in source
    assert "src.maintenance.offline_runtime" in source
