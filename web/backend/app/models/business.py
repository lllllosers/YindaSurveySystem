from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base_class import Base


class BusinessGrant(Base):
    __tablename__ = "business_grants"
    __table_args__ = (Index("ix_business_grants_user_project", "user_uid", "project_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_uid: Mapped[str] = mapped_column(String(32), ForeignKey("users.user_uid"), nullable=False)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"))
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    unit_uid: Mapped[str | None] = mapped_column(String(32))
    granted_by: Mapped[str] = mapped_column(String(32), nullable=False)
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    revoked_by: Mapped[str | None] = mapped_column(String(32))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
