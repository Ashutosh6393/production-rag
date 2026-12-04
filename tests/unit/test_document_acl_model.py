from sqlalchemy import ForeignKeyConstraint, UniqueConstraint

from app.db.base import Base
from app.db.models import DocumentACL, DocumentACLPrincipalType, DocumentPermission


def test_document_acl_table_is_registered_and_exported() -> None:
    assert "document_acls" in Base.metadata.tables
    assert DocumentACL.__table__ is Base.metadata.tables["document_acls"]


def test_document_acl_stores_tenant_document_subject_and_permission() -> None:
    expected = {
        "id",
        "created_at",
        "updated_at",
        "tenant_id",
        "document_id",
        "principal_type",
        "principal_id",
        "permission",
    }

    assert expected <= set(DocumentACL.__table__.columns.keys())


def test_document_acl_has_user_group_and_permission_values() -> None:
    assert [item.value for item in DocumentACLPrincipalType] == ["USER", "GROUP"]
    assert [item.value for item in DocumentPermission] == ["READ", "WRITE", "ADMIN"]
    assert set(DocumentACL.__table__.c.principal_type.type.enums) == {item.value for item in DocumentACLPrincipalType}
    assert set(DocumentACL.__table__.c.permission.type.enums) == {item.value for item in DocumentPermission}


def test_document_acl_links_tenant_to_the_matching_document() -> None:
    constraint = next(
        item
        for item in DocumentACL.__table__.constraints
        if isinstance(item, ForeignKeyConstraint)
        and tuple(column.name for column in item.columns) == ("tenant_id", "document_id")
    )

    assert tuple(element.target_fullname for element in constraint.elements) == (
        "documents.tenant_id",
        "documents.id",
    )


def test_document_acl_prevents_duplicate_subject_permission_grants() -> None:
    unique_keys = {
        tuple(column.name for column in item.columns)
        for item in DocumentACL.__table__.constraints
        if isinstance(item, UniqueConstraint)
    }

    assert ("tenant_id", "document_id", "principal_type", "principal_id", "permission") in unique_keys


def test_document_acl_constraint_names_are_unique() -> None:
    names = [item.name for item in DocumentACL.__table__.constraints]

    assert len(names) == len(set(names))
