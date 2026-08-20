from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.product_category_classification import (
    CategoryScoringRoute,
    ProductCategoryClassificationStatus,
    ProductCategoryDecision,
    ProductCategoryDecisionSource,
    ProductCategoryFailureStage,
    ProductCategoryHumanReviewReason,
    ProductCategoryProjectionStatus,
)
from app.infrastructure.db.base import Base
from app.shared.constants import EMBEDDING_LEASE_OWNER_MAX_LENGTH, SHA256_HEX_DIGEST_LENGTH


CLASSIFICATION_STATUS_MAX_LENGTH = 32
CLASSIFICATION_DECISION_MAX_LENGTH = 16
CLASSIFICATION_SOURCE_MAX_LENGTH = 32
CLASSIFICATION_REASON_MAX_LENGTH = 64
CLASSIFICATION_FAILURE_STAGE_MAX_LENGTH = 32
CLASSIFICATION_ERROR_CODE_MAX_LENGTH = 128
CLASSIFICATION_CATEGORY_NAME_MAX_LENGTH = 255
CLASSIFICATION_MODEL_MAX_LENGTH = 128
CLASSIFICATION_PROMPT_VERSION_MAX_LENGTH = 32
CLASSIFICATION_SCORE_PRECISION = 9
CLASSIFICATION_SCORE_SCALE = 8


def _sql_values(values: list[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


STATUS_SQL_VALUES = _sql_values([item.value for item in ProductCategoryClassificationStatus])
DECISION_SQL_VALUES = _sql_values([item.value for item in ProductCategoryDecision])
SOURCE_SQL_VALUES = _sql_values([item.value for item in ProductCategoryDecisionSource])
FAILURE_STAGE_SQL_VALUES = _sql_values([item.value for item in ProductCategoryFailureStage])
REVIEW_REASON_SQL_VALUES = _sql_values([item.value for item in ProductCategoryHumanReviewReason])
PROJECTION_STATUS_SQL_VALUES = _sql_values([item.value for item in ProductCategoryProjectionStatus])
SCORING_ROUTE_SQL_VALUES = _sql_values([item.value for item in CategoryScoringRoute])
SHA256_SQL_PATTERN = f"^[0-9a-f]{{{SHA256_HEX_DIGEST_LENGTH}}}$"


class ProductCategoryClassificationAnalysisModel(Base):
    """每个 Product 唯一的当前分类任务；历史结论保存到子表。"""

    __tablename__ = "product_category_classification_analyses"
    __table_args__ = (
        CheckConstraint(f"status IN ({STATUS_SQL_VALUES})", name="ck_product_category_classification_status"),
        CheckConstraint(
            f"machine_decision IN ({DECISION_SQL_VALUES})",
            name="ck_product_category_classification_machine_decision",
        ),
        CheckConstraint(
            f"final_decision IN ({DECISION_SQL_VALUES})",
            name="ck_product_category_classification_final_decision",
        ),
        CheckConstraint(
            "(machine_decision = 'CATEGORY' AND machine_category_id IS NOT NULL) OR "
            "(machine_decision = 'UNKNOWN' AND machine_category_id IS NULL)",
            name="ck_product_category_classification_machine_assignment",
        ),
        CheckConstraint(
            "(final_decision = 'CATEGORY' AND final_category_id IS NOT NULL) OR "
            "(final_decision IN ('UNKNOWN', 'OTHER') AND final_category_id IS NULL)",
            name="ck_product_category_classification_final_assignment",
        ),
        CheckConstraint(
            f"decision_source IS NULL OR decision_source IN ({SOURCE_SQL_VALUES})",
            name="ck_product_category_classification_source",
        ),
        CheckConstraint(
            f"review_reason IS NULL OR review_reason IN ({REVIEW_REASON_SQL_VALUES})",
            name="ck_product_category_classification_review_reason",
        ),
        CheckConstraint(
            f"failure_stage IS NULL OR failure_stage IN ({FAILURE_STAGE_SQL_VALUES})",
            name="ck_product_category_classification_failure_stage",
        ),
        CheckConstraint(
            f"projection_status IN ({PROJECTION_STATUS_SQL_VALUES})",
            name="ck_product_category_classification_projection_status",
        ),
        CheckConstraint("version >= 1", name="ck_product_category_classification_version"),
        CheckConstraint("run_count >= 0", name="ck_product_category_classification_run_count"),
        CheckConstraint("attempt_count >= 0", name="ck_product_category_classification_attempt_count"),
        CheckConstraint(
            "(lease_owner IS NULL) = (lease_until IS NULL)",
            name="ck_product_category_classification_lease_pair",
        ),
        CheckConstraint(
            "lease_owner IS NULL OR status = 'RUNNING'",
            name="ck_product_category_classification_lease_running",
        ),
        UniqueConstraint("product_id", name="uq_product_category_classification_product"),
        Index(
            "ix_product_category_classification_claim",
            "status",
            "lease_until",
            "updated_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(CLASSIFICATION_STATUS_MAX_LENGTH), nullable=False)
    machine_decision: Mapped[str] = mapped_column(String(CLASSIFICATION_DECISION_MAX_LENGTH), nullable=False)
    machine_category_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("product_categories.id", ondelete="RESTRICT"), nullable=True
    )
    final_decision: Mapped[str] = mapped_column(String(CLASSIFICATION_DECISION_MAX_LENGTH), nullable=False)
    final_category_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("product_categories.id", ondelete="RESTRICT"), nullable=True
    )
    decision_source: Mapped[str | None] = mapped_column(String(CLASSIFICATION_SOURCE_MAX_LENGTH), nullable=True)
    review_reason: Mapped[str | None] = mapped_column(String(CLASSIFICATION_REASON_MAX_LENGTH), nullable=True)
    failure_stage: Mapped[str | None] = mapped_column(String(CLASSIFICATION_FAILURE_STAGE_MAX_LENGTH), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(CLASSIFICATION_ERROR_CODE_MAX_LENGTH), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    run_count: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(EMBEDDING_LEASE_OWNER_MAX_LENGTH), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    projection_status: Mapped[str] = mapped_column(String(CLASSIFICATION_STATUS_MAX_LENGTH), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductCategoryClassificationRunModel(Base):
    """一次机器分类的不可变输入、分数、证据和结论快照。"""

    __tablename__ = "product_category_classification_runs"
    __table_args__ = (
        CheckConstraint("run_number >= 1", name="ck_product_category_classification_runs_number"),
        CheckConstraint(
            f"product_profile_fingerprint ~ '{SHA256_SQL_PATTERN}'",
            name="ck_product_category_classification_runs_profile_fingerprint",
        ),
        CheckConstraint(
            f"taxonomy_fingerprint ~ '{SHA256_SQL_PATTERN}'",
            name="ck_product_category_classification_runs_taxonomy_fingerprint",
        ),
        CheckConstraint("jsonb_typeof(weights) = 'object'", name="ck_product_category_classification_runs_weights"),
        CheckConstraint("jsonb_typeof(scores) = 'array'", name="ck_product_category_classification_runs_scores"),
        CheckConstraint("jsonb_typeof(boundary_snapshot) IN ('object', 'null')", name="ck_product_category_classification_runs_boundary"),
        CheckConstraint("jsonb_typeof(rag_evidence) = 'array'", name="ck_product_category_classification_runs_rag"),
        CheckConstraint(f"scoring_route IN ({SCORING_ROUTE_SQL_VALUES})", name="ck_product_category_classification_runs_route"),
        CheckConstraint(f"machine_decision IN ({DECISION_SQL_VALUES})", name="ck_product_category_classification_runs_decision"),
        CheckConstraint(
            "(machine_decision = 'CATEGORY' AND machine_category_id IS NOT NULL) OR "
            "(machine_decision = 'UNKNOWN' AND machine_category_id IS NULL)",
            name="ck_product_category_classification_runs_assignment",
        ),
        UniqueConstraint(
            "analysis_id",
            "run_number",
            name="uq_product_category_classification_runs_analysis_number",
        ),
        Index("ix_product_category_classification_runs_analysis", "analysis_id", "run_number"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    analysis_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_category_classification_analyses.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_number: Mapped[int] = mapped_column(Integer, nullable=False)
    product_profile_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    product_profile_fingerprint: Mapped[str] = mapped_column(CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=False)
    taxonomy_fingerprint: Mapped[str] = mapped_column(CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=False)
    weights: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False)
    score_threshold: Mapped[Decimal] = mapped_column(Numeric(CLASSIFICATION_SCORE_PRECISION, CLASSIFICATION_SCORE_SCALE), nullable=False)
    ambiguity_margin: Mapped[Decimal] = mapped_column(Numeric(CLASSIFICATION_SCORE_PRECISION, CLASSIFICATION_SCORE_SCALE), nullable=False)
    scores: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    top1_category_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("product_categories.id", ondelete="RESTRICT"), nullable=False)
    top1_category_name: Mapped[str] = mapped_column(String(CLASSIFICATION_CATEGORY_NAME_MAX_LENGTH), nullable=False)
    top1_score: Mapped[Decimal] = mapped_column(Numeric(CLASSIFICATION_SCORE_PRECISION, CLASSIFICATION_SCORE_SCALE), nullable=False)
    top2_category_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("product_categories.id", ondelete="RESTRICT"), nullable=False)
    top2_category_name: Mapped[str] = mapped_column(String(CLASSIFICATION_CATEGORY_NAME_MAX_LENGTH), nullable=False)
    top2_score: Mapped[Decimal] = mapped_column(Numeric(CLASSIFICATION_SCORE_PRECISION, CLASSIFICATION_SCORE_SCALE), nullable=False)
    score_gap: Mapped[Decimal] = mapped_column(Numeric(CLASSIFICATION_SCORE_PRECISION, CLASSIFICATION_SCORE_SCALE), nullable=False)
    scoring_route: Mapped[str] = mapped_column(String(CLASSIFICATION_SOURCE_MAX_LENGTH), nullable=False)
    boundary_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("product_category_boundaries.id", ondelete="RESTRICT"), nullable=True)
    boundary_snapshot: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    rag_evidence: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    llm_decision: Mapped[str | None] = mapped_column(String(CLASSIFICATION_CATEGORY_NAME_MAX_LENGTH), nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(CLASSIFICATION_MODEL_MAX_LENGTH), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(CLASSIFICATION_PROMPT_VERSION_MAX_LENGTH), nullable=True)
    machine_decision: Mapped[str] = mapped_column(String(CLASSIFICATION_DECISION_MAX_LENGTH), nullable=False)
    machine_category_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("product_categories.id", ondelete="RESTRICT"), nullable=True)
    decision_source: Mapped[str | None] = mapped_column(String(CLASSIFICATION_SOURCE_MAX_LENGTH), nullable=True)
    review_reason: Mapped[str | None] = mapped_column(String(CLASSIFICATION_REASON_MAX_LENGTH), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductCategoryHumanReviewModel(Base):
    """不覆盖机器运行历史的追加式人工类别结论。"""

    __tablename__ = "product_category_human_reviews"
    __table_args__ = (
        CheckConstraint("decision IN ('CATEGORY', 'OTHER')", name="ck_product_category_human_reviews_decision"),
        CheckConstraint(
            "(decision = 'CATEGORY' AND category_id IS NOT NULL) OR "
            "(decision = 'OTHER' AND category_id IS NULL)",
            name="ck_product_category_human_reviews_assignment",
        ),
        CheckConstraint("analysis_version >= 1", name="ck_product_category_human_reviews_version"),
        Index("ix_product_category_human_reviews_analysis", "analysis_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    analysis_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_category_classification_analyses.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey("product_category_classification_runs.id", ondelete="RESTRICT"),
        nullable=True,
    )
    analysis_version: Mapped[int] = mapped_column(Integer, nullable=False)
    decision: Mapped[str] = mapped_column(String(CLASSIFICATION_DECISION_MAX_LENGTH), nullable=False)
    category_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("product_categories.id", ondelete="RESTRICT"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
