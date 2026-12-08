from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class AccessAudit(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "access_audits"
    __table_args__ = (
        CheckConstraint("length(trim(action)) > 0", name="action_nonblank"),
        CheckConstraint("outcome IN ('SUCCESS', 'DENIED')", name="valid_outcome"),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[UUID | None] = mapped_column()
