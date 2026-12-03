from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

from app.db.base import Base
from app.db.models.document import Document
from app.db.models.document_version import DocumentVersion
from app.db.models.enums import DocumentVersionStatus
from app.db.models.tenant import Tenant


def _checks(model: type) -> list[str]:
    return [str(constraint.sqltext) for constraint in model.__table__.constraints if isinstance(constraint, CheckConstraint)]


def _unique_columns(model: type) -> set[tuple[str, ...]]:
    return {
        tuple(column.name for column in constraint.columns)
        for constraint in model.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    }


def _foreign_keys(model: type) -> list[ForeignKeyConstraint]:
    return [
        constraint
        for constraint in model.__table__.constraints
        if isinstance(constraint, ForeignKeyConstraint)
    ]


def test_document_tables_are_registered_with_shared_metadata() -> None:
    assert {"tenants", "documents", "document_versions"} <= set(Base.metadata.tables)


def test_tenant_has_identity_timestamps_and_unique_slug() -> None:
    table = Tenant.__table__

    assert {"id", "created_at", "updated_at", "name", "slug", "is_active"} <= set(table.columns.keys())
    assert ("slug",) in _unique_columns(Tenant)
    assert any("name" in check and "trim" in check for check in _checks(Tenant))
    assert any("slug" in check and "trim" in check for check in _checks(Tenant))


def test_document_is_scoped_to_tenant_and_published_version() -> None:
    table = Document.__table__

    assert {"tenant_id", "title", "description", "published_version_id", "archived_at"} <= set(
        table.columns.keys()
    )
    assert ("tenant_id", "id") in _unique_columns(Document)
    assert any(
        tuple(column.name for column in constraint.columns) == ("id", "published_version_id")
        and tuple(element.target_fullname for element in constraint.elements)
        == ("document_versions.document_id", "document_versions.id")
        for constraint in _foreign_keys(Document)
    )
    assert table.c.published_version_id.nullable is True


def test_document_version_has_tenant_scoped_document_and_unique_number() -> None:
    table = DocumentVersion.__table__

    assert {
        "tenant_id",
        "document_id",
        "version_number",
        "status",
        "original_filename",
        "media_type",
        "source_object_key",
        "content_sha256",
        "size_bytes",
    } <= set(table.columns.keys())
    assert ("document_id", "version_number") in _unique_columns(DocumentVersion)
    assert ("document_id", "id") in _unique_columns(DocumentVersion)
    assert any(
        tuple(column.name for column in constraint.columns) == ("tenant_id", "document_id")
        and tuple(element.target_fullname for element in constraint.elements)
        == ("documents.tenant_id", "documents.id")
        for constraint in _foreign_keys(DocumentVersion)
    )


def test_document_version_status_values_match_lifecycle() -> None:
    assert [status.value for status in DocumentVersionStatus] == [
        "UPLOADING",
        "QUEUED",
        "PROCESSING",
        "INDEXING",
        "READY",
        "FAILED",
        "CANCELLED",
    ]
    assert set(DocumentVersion.__table__.c.status.type.enums) == {
        status.value for status in DocumentVersionStatus
    }


def test_document_version_checks_size_hash_and_required_source_fields() -> None:
    checks = _checks(DocumentVersion)
    combined = " ".join(checks).lower()

    assert any("version_number" in check and "> 0" in check for check in checks)
    assert any("size_bytes" in check and "> 0" in check for check in checks)
    assert "content_sha256" in combined
    assert "[0-9a-f]" in combined
    assert all(field in combined for field in ("source_object_key", "original_filename", "media_type"))
    assert all(status.lower() in combined for status in ("queued", "processing", "indexing", "ready"))


def test_document_version_constraint_names_are_unique() -> None:
    names = [constraint.name for constraint in DocumentVersion.__table__.constraints]

    assert len(names) == len(set(names))
