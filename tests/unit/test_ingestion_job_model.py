from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

from app.db.base import Base
from app.db.models import DocumentVersion, IngestionJob, IngestionJobStatus


def _checks(model: type) -> list[str]:
    return [str(constraint.sqltext) for constraint in model.__table__.constraints if isinstance(constraint, CheckConstraint)]


def test_ingestion_job_table_is_registered_and_exported() -> None:
    assert "ingestion_jobs" in Base.metadata.tables
    assert IngestionJob.__table__ is Base.metadata.tables["ingestion_jobs"]


def test_ingestion_job_has_processing_and_lease_fields() -> None:
    expected = {
        "id",
        "created_at",
        "updated_at",
        "tenant_id",
        "document_id",
        "document_version_id",
        "status",
        "attempt_count",
        "max_attempts",
        "available_at",
        "started_at",
        "completed_at",
        "heartbeat_at",
        "lease_owner",
        "lease_expires_at",
        "last_error_code",
        "last_error_message",
        "idempotency_key",
    }

    assert expected <= set(IngestionJob.__table__.columns.keys())


def test_ingestion_job_status_values_and_defaults() -> None:
    status = IngestionJob.__table__.c.status
    attempts = IngestionJob.__table__.c.attempt_count
    max_attempts = IngestionJob.__table__.c.max_attempts

    assert [item.value for item in IngestionJobStatus] == [
        "PENDING",
        "RUNNING",
        "SUCCEEDED",
        "FAILED",
        "CANCELLED",
    ]
    assert set(status.type.enums) == {item.value for item in IngestionJobStatus}
    assert status.default.arg is IngestionJobStatus.PENDING
    assert status.server_default is not None
    assert attempts.default.arg == 0
    assert max_attempts.default.arg == 3


def test_ingestion_job_is_scoped_to_one_tenant_document_version() -> None:
    constraints = [
        item for item in IngestionJob.__table__.constraints if isinstance(item, ForeignKeyConstraint)
    ]
    version_constraint = next(
        item
        for item in constraints
        if tuple(column.name for column in item.columns)
        == ("tenant_id", "document_id", "document_version_id")
    )

    assert tuple(element.target_fullname for element in version_constraint.elements) == (
        "document_versions.tenant_id",
        "document_versions.document_id",
        "document_versions.id",
    )
    assert ("tenant_id", "document_id", "id") in {
        tuple(column.name for column in item.columns)
        for item in DocumentVersion.__table__.constraints
        if isinstance(item, UniqueConstraint)
    }


def test_ingestion_job_has_tenant_scoped_idempotency_key() -> None:
    unique_keys = {
        tuple(column.name for column in item.columns)
        for item in IngestionJob.__table__.constraints
        if isinstance(item, UniqueConstraint)
    }

    assert ("tenant_id", "idempotency_key") in unique_keys


def test_ingestion_job_checks_attempts_state_and_lease_fields() -> None:
    checks = " ".join(_checks(IngestionJob)).lower()

    assert "attempt_count" in checks
    assert "max_attempts" in checks
    assert "pending" in checks
    assert "running" in checks
    assert "completed_at" in checks
    assert "lease_owner" in checks
    assert "lease_expires_at" in checks


def test_ingestion_job_constraint_names_are_unique() -> None:
    names = [item.name for item in IngestionJob.__table__.constraints]

    assert len(names) == len(set(names))
