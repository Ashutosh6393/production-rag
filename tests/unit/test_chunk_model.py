from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

from app.db.base import Base
from app.db.models import Chunk, DocumentVersion


def test_chunk_table_is_registered_and_exported() -> None:
    assert "document_chunks" in Base.metadata.tables
    assert Chunk.__table__ is Base.metadata.tables["document_chunks"]


def test_chunk_stores_versioned_source_data() -> None:
    expected_columns = {
        "id",
        "created_at",
        "updated_at",
        "tenant_id",
        "document_id",
        "document_version_id",
        "chunk_id",
        "chunk_index",
        "text",
        "source_name",
        "page_numbers",
        "metadata",
    }

    assert expected_columns <= set(Chunk.__table__.columns.keys())
    assert Chunk.__table__.c["metadata"].nullable is False
    assert Chunk.metadata_payload is not None


def test_chunk_is_linked_to_matching_tenant_document_and_version() -> None:
    constraint = next(
        item
        for item in Chunk.__table__.constraints
        if isinstance(item, ForeignKeyConstraint)
        and tuple(column.name for column in item.columns)
        == ("tenant_id", "document_id", "document_version_id")
    )

    assert tuple(element.target_fullname for element in constraint.elements) == (
        "document_versions.tenant_id",
        "document_versions.document_id",
        "document_versions.id",
    )
    assert ("tenant_id", "document_id", "id") in {
        tuple(column.name for column in item.columns)
        for item in DocumentVersion.__table__.constraints
        if isinstance(item, UniqueConstraint)
    }


def test_chunk_id_and_position_are_unique_within_a_version() -> None:
    unique_keys = {
        tuple(column.name for column in item.columns)
        for item in Chunk.__table__.constraints
        if isinstance(item, UniqueConstraint)
    }

    assert ("document_version_id", "chunk_id") in unique_keys
    assert ("document_version_id", "chunk_index") in unique_keys


def test_chunk_checks_order_and_nonblank_content() -> None:
    checks = " ".join(
        str(item.sqltext).lower()
        for item in Chunk.__table__.constraints
        if isinstance(item, CheckConstraint)
    )

    assert "chunk_index >= 0" in checks
    assert "chunk_id" in checks
    assert "text" in checks
    assert "source_name" in checks


def test_chunk_constraint_names_are_unique() -> None:
    names = [item.name for item in Chunk.__table__.constraints]

    assert len(names) == len(set(names))
