from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, JSON, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base_class import Base


class HandoverRun(Base):
    __tablename__ = "handover_runs"
    uid: Mapped[str] = mapped_column(String(32), primary_key=True)
    unit_uid: Mapped[str] = mapped_column(String(32), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    database_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    media_sha256: Mapped[str | None] = mapped_column(String(64))
    actor_uid: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    summary_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HandoverRecord(Base):
    __tablename__ = "handover_records"
    __table_args__ = (UniqueConstraint("source_uid", "source_sha256", name="uq_handover_record_version"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_uid: Mapped[str] = mapped_column(ForeignKey("handover_runs.uid"), index=True)
    source_uid: Mapped[str] = mapped_column(String(32), nullable=False)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    stage: Mapped[str] = mapped_column(String(24), nullable=False)
    snapshot_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    action_json: Mapped[dict | None] = mapped_column(JSON)


class FormalVersion(Base):
    __tablename__ = "formal_versions"
    __table_args__ = (UniqueConstraint("record_uid", "content_sha256", name="uq_formal_version_identity"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    record_uid: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
