from uuid import UUID

from sqlalchemy import Enum, ForeignKeyConstraint, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.models.enums import DocumentACLPrincipalType, DocumentPermission


class DocumentACL(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "document_acls"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "principal_type",
            "principal_id",
            "permission",
            name="uq_document_acls_subject_permission",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="document_acl_tenant_document",
            ondelete="RESTRICT",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    document_id: Mapped[UUID] = mapped_column(nullable=False)
    principal_type: Mapped[DocumentACLPrincipalType] = mapped_column(
        Enum(
            DocumentACLPrincipalType,
            name="document_acl_principal_type",
            values_callable=lambda values: [value.value for value in values],
        ),
        nullable=False,
    )
    principal_id: Mapped[UUID] = mapped_column(nullable=False)
    permission: Mapped[DocumentPermission] = mapped_column(
        Enum(
            DocumentPermission,
            name="document_permission",
            values_callable=lambda values: [value.value for value in values],
        ),
        nullable=False,
    )
