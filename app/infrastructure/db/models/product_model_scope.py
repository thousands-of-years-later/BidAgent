from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.product_model_scope import ProductModelScopeAnalysisStatus
from app.infrastructure.db.base import Base
from app.shared.constants import OBJECT_KEY_MAX_LENGTH


MODEL_SCOPE_STATUS_MAX_LENGTH = 16
MODEL_SCOPE_ERROR_CODE_MAX_LENGTH = 128
MODEL_SCOPE_WORKER_ID_MAX_LENGTH = 128
MODEL_SCOPE_STATUS_SQL_VALUES = ", ".join(
    f"'{status.value}'" for status in ProductModelScopeAnalysisStatus
)


class ProductModelScopeAnalysisModel(Base):
    """最终为 MULTIPLE 的父分析对应的唯一逐块型号范围任务。"""

    __tablename__ = "product_document_model_scope_analyses"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({MODEL_SCOPE_STATUS_SQL_VALUES})",
            name="ck_product_model_scope_status",
        ),
        CheckConstraint(
            "jsonb_array_length(models) >= 2",
            name="ck_product_model_scope_models_multiple",
        ),
        CheckConstraint(
            "version >= 1",
            name="ck_product_model_scope_version_positive",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_product_model_scope_attempt_non_negative",
        ),
        UniqueConstraint(
            "product_scope_analysis_id",
            name="uq_product_model_scope_parent_analysis",
        ),
        Index("ix_product_model_scope_claim", "status", "lease_until"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_scope_analysis_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_document_scope_analyses.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(MODEL_SCOPE_STATUS_MAX_LENGTH), nullable=False
    )
    models: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    result_object_key: Mapped[str | None] = mapped_column(
        String(OBJECT_KEY_MAX_LENGTH), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(
        String(MODEL_SCOPE_ERROR_CODE_MAX_LENGTH), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(
        String(MODEL_SCOPE_WORKER_ID_MAX_LENGTH), nullable=True
    )
    lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
