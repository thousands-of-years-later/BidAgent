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

from app.domain.product_document_scope import (
    ProductScopeAnalysisStage,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)
from app.infrastructure.db.base import Base
from app.shared.constants import OBJECT_KEY_MAX_LENGTH


ANALYSIS_STATUS_MAX_LENGTH = 32
ANALYSIS_DECISION_MAX_LENGTH = 16
ANALYSIS_STAGE_MAX_LENGTH = 32
ANALYSIS_ERROR_CODE_MAX_LENGTH = 128
WORKER_ID_MAX_LENGTH = 128


def _sql_values(values: list[str]) -> str:
    """构建只包含内部枚举常量的 SQL CHECK 值列表。"""
    return ", ".join(f"'{value}'" for value in values)


ANALYSIS_STATUS_SQL_VALUES = _sql_values(
    [status.value for status in ProductScopeAnalysisStatus]
)
ANALYSIS_DECISION_SQL_VALUES = _sql_values(
    [decision.value for decision in ProductScopeDecision]
)
ANALYSIS_STAGE_SQL_VALUES = _sql_values(
    [stage.value for stage in ProductScopeAnalysisStage]
)


class ProductScopeAnalysisModel(Base):
    """一份源文档唯一的产品数量分析任务。"""

    __tablename__ = "product_document_scope_analyses"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({ANALYSIS_STATUS_SQL_VALUES})",
            name="ck_product_scope_analysis_status",
        ),
        CheckConstraint(
            f"machine_decision IN ({ANALYSIS_DECISION_SQL_VALUES})",
            name="ck_product_scope_machine_decision",
        ),
        CheckConstraint(
            f"final_decision IN ({ANALYSIS_DECISION_SQL_VALUES})",
            name="ck_product_scope_final_decision",
        ),
        CheckConstraint("version >= 1", name="ck_product_scope_version_positive"),
        CheckConstraint(
            "attempt_count >= 0", name="ck_product_scope_attempt_count_non_negative"
        ),
        UniqueConstraint("document_id", name="uq_product_scope_analysis_document"),
        Index("ix_product_scope_analysis_claim", "status", "lease_until"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    document_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("ori_documents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(ANALYSIS_STATUS_MAX_LENGTH), nullable=False)
    machine_decision: Mapped[str] = mapped_column(
        String(ANALYSIS_DECISION_MAX_LENGTH), nullable=False
    )
    final_decision: Mapped[str] = mapped_column(
        String(ANALYSIS_DECISION_MAX_LENGTH), nullable=False
    )
    products: Mapped[list[dict[str, str | None]]] = mapped_column(
        JSONB, nullable=False
    )
    source_stage: Mapped[str | None] = mapped_column(
        String(ANALYSIS_STAGE_MAX_LENGTH), nullable=True
    )
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    middle_json_object_key: Mapped[str | None] = mapped_column(
        String(OBJECT_KEY_MAX_LENGTH), nullable=True
    )
    content_list_object_key: Mapped[str | None] = mapped_column(
        String(OBJECT_KEY_MAX_LENGTH), nullable=True
    )
    document_ir_object_key: Mapped[str | None] = mapped_column(
        String(OBJECT_KEY_MAX_LENGTH), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(
        String(ANALYSIS_ERROR_CODE_MAX_LENGTH), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(
        String(WORKER_ID_MAX_LENGTH), nullable=True
    )
    lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductScopeAnalysisStepModel(Base):
    """每次 LLM 阶段调用的结构化证据审计记录。"""

    __tablename__ = "product_document_analysis_steps"
    __table_args__ = (
        CheckConstraint(
            f"stage IN ({ANALYSIS_STAGE_SQL_VALUES})",
            name="ck_product_scope_step_stage",
        ),
        CheckConstraint(
            f"decision IN ({ANALYSIS_DECISION_SQL_VALUES})",
            name="ck_product_scope_step_decision",
        ),
        CheckConstraint("attempt_number >= 1", name="ck_product_scope_step_attempt"),
        UniqueConstraint(
            "analysis_id",
            "stage",
            "attempt_number",
            name="uq_product_scope_step_attempt",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    analysis_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_document_scope_analyses.id", ondelete="RESTRICT"),
        nullable=False,
    )
    stage: Mapped[str] = mapped_column(String(ANALYSIS_STAGE_MAX_LENGTH), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    candidate_block_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    decision: Mapped[str] = mapped_column(
        String(ANALYSIS_DECISION_MAX_LENGTH), nullable=False
    )
    output_json: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductScopeHumanReviewModel(Base):
    """不覆盖机器结论的人工最终判定历史。"""

    __tablename__ = "product_document_human_reviews"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('SINGLE', 'MULTIPLE')",
            name="ck_product_scope_review_decision",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    analysis_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_document_scope_analyses.id", ondelete="RESTRICT"),
        nullable=False,
    )
    decision: Mapped[str] = mapped_column(
        String(ANALYSIS_DECISION_MAX_LENGTH), nullable=False
    )
    products: Mapped[list[dict[str, str | None]]] = mapped_column(
        JSONB, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
