from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CHAR,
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

from app.domain.bid_device_category_classification import (
    BidDeviceCategoryClassificationStatus,
    BidDeviceCategoryDecision,
    BidDeviceCategoryDecisionSource,
    BidDeviceCategoryFailureStage,
    BidDeviceCategoryReviewReason,
)
from app.infrastructure.db.base import Base
from app.shared.constants import EMBEDDING_LEASE_OWNER_MAX_LENGTH, SHA256_HEX_DIGEST_LENGTH


DEVICE_CATEGORY_STATUS_MAX_LENGTH = 32
DEVICE_CATEGORY_DECISION_MAX_LENGTH = 16
DEVICE_CATEGORY_SOURCE_MAX_LENGTH = 32
DEVICE_CATEGORY_REASON_MAX_LENGTH = 64
DEVICE_CATEGORY_STAGE_MAX_LENGTH = 32
DEVICE_CATEGORY_ERROR_CODE_MAX_LENGTH = 128


def _sql_values(values: list[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


STATUS_VALUES = _sql_values(
    [item.value for item in BidDeviceCategoryClassificationStatus]
)
DECISION_VALUES = _sql_values([item.value for item in BidDeviceCategoryDecision])
SOURCE_VALUES = _sql_values([item.value for item in BidDeviceCategoryDecisionSource])
REASON_VALUES = _sql_values([item.value for item in BidDeviceCategoryReviewReason])
STAGE_VALUES = _sql_values([item.value for item in BidDeviceCategoryFailureStage])
SHA256_SQL_PATTERN = f"^[0-9a-f]{{{SHA256_HEX_DIGEST_LENGTH}}}$"


class BidDeviceCategoryClassificationAnalysisModel(Base):
    """每台派生设备唯一的类别判定当前状态。"""

    __tablename__ = "bid_device_category_classification_analyses"
    __table_args__ = (
        CheckConstraint(f"status IN ({STATUS_VALUES})", name="ck_bid_device_category_status"),
        CheckConstraint(
            "machine_decision IN ('CATEGORY','UNKNOWN')",
            name="ck_bid_device_category_machine_decision",
        ),
        CheckConstraint(
            f"final_decision IN ({DECISION_VALUES})",
            name="ck_bid_device_category_final_decision",
        ),
        CheckConstraint(
            "(machine_decision = 'CATEGORY' AND machine_category_id IS NOT NULL) OR "
            "(machine_decision = 'UNKNOWN' AND machine_category_id IS NULL)",
            name="ck_bid_device_category_machine_assignment",
        ),
        CheckConstraint(
            "(final_decision = 'CATEGORY' AND final_category_id IS NOT NULL) OR "
            "(final_decision IN ('OTHER','UNKNOWN') AND final_category_id IS NULL)",
            name="ck_bid_device_category_final_assignment",
        ),
        CheckConstraint(
            f"decision_source IS NULL OR decision_source IN ({SOURCE_VALUES})",
            name="ck_bid_device_category_source",
        ),
        CheckConstraint(
            f"review_reason IS NULL OR review_reason IN ({REASON_VALUES})",
            name="ck_bid_device_category_review_reason",
        ),
        CheckConstraint(
            f"failure_stage IS NULL OR failure_stage IN ({STAGE_VALUES})",
            name="ck_bid_device_category_failure_stage",
        ),
        CheckConstraint("version >= 1", name="ck_bid_device_category_version"),
        CheckConstraint("generation >= 1", name="ck_bid_device_category_generation"),
        CheckConstraint("run_count >= 0", name="ck_bid_device_category_run_count"),
        CheckConstraint("attempt_count >= 0", name="ck_bid_device_category_attempt_count"),
        CheckConstraint(
            "(lease_owner IS NULL) = (lease_until IS NULL)",
            name="ck_bid_device_category_lease_pair",
        ),
        CheckConstraint(
            "lease_owner IS NULL OR status = 'RUNNING'",
            name="ck_bid_device_category_lease_running",
        ),
        CheckConstraint(
            "(status = 'FAILED') = (failure_stage IS NOT NULL AND error_code IS NOT NULL)",
            name="ck_bid_device_category_failure_state",
        ),
        UniqueConstraint("device_id", name="uq_bid_device_category_device"),
        Index(
            "ix_bid_device_category_claim",
            "status",
            "lease_until",
            "updated_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    device_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_tender_devices.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(DEVICE_CATEGORY_STATUS_MAX_LENGTH), nullable=False)
    machine_decision: Mapped[str] = mapped_column(String(DEVICE_CATEGORY_DECISION_MAX_LENGTH), nullable=False)
    machine_category_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("product_categories.id", ondelete="RESTRICT")
    )
    final_decision: Mapped[str] = mapped_column(String(DEVICE_CATEGORY_DECISION_MAX_LENGTH), nullable=False)
    final_category_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("product_categories.id", ondelete="RESTRICT")
    )
    decision_source: Mapped[str | None] = mapped_column(String(DEVICE_CATEGORY_SOURCE_MAX_LENGTH))
    review_reason: Mapped[str | None] = mapped_column(String(DEVICE_CATEGORY_REASON_MAX_LENGTH))
    failure_stage: Mapped[str | None] = mapped_column(String(DEVICE_CATEGORY_STAGE_MAX_LENGTH))
    error_code: Mapped[str | None] = mapped_column(String(DEVICE_CATEGORY_ERROR_CODE_MAX_LENGTH))
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    run_count: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(EMBEDDING_LEASE_OWNER_MAX_LENGTH))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BidDeviceCategoryClassificationRunModel(Base):
    """不可变的名称匹配、稀疏分数、证据和机器结论。"""

    __tablename__ = "bid_device_category_classification_runs"
    __table_args__ = (
        CheckConstraint("run_number >= 1", name="ck_bid_device_category_runs_number"),
        CheckConstraint(
            f"device_input_fingerprint ~ '{SHA256_SQL_PATTERN}'",
            name="ck_bid_device_category_runs_input_fingerprint",
        ),
        CheckConstraint(
            f"taxonomy_fingerprint ~ '{SHA256_SQL_PATTERN}'",
            name="ck_bid_device_category_runs_taxonomy_fingerprint",
        ),
        CheckConstraint(
            "jsonb_typeof(run_data) = 'object'",
            name="ck_bid_device_category_runs_data",
        ),
        UniqueConstraint(
            "analysis_id",
            "run_number",
            name="uq_bid_device_category_runs_analysis_number",
        ),
        Index("ix_bid_device_category_runs_analysis", "analysis_id", "run_number"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    analysis_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "bid_device_category_classification_analyses.id", ondelete="CASCADE"
        ),
        nullable=False,
    )
    run_number: Mapped[int] = mapped_column(Integer, nullable=False)
    device_input_fingerprint: Mapped[str] = mapped_column(
        CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=False
    )
    taxonomy_fingerprint: Mapped[str] = mapped_column(
        CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=False
    )
    run_data: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BidDeviceCategoryHumanReviewModel(Base):
    """人工复核只追加，不覆盖机器运行历史。"""

    __tablename__ = "bid_device_category_human_reviews"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('CATEGORY','OTHER')",
            name="ck_bid_device_category_reviews_decision",
        ),
        CheckConstraint(
            "(decision = 'CATEGORY' AND category_id IS NOT NULL) OR "
            "(decision = 'OTHER' AND category_id IS NULL)",
            name="ck_bid_device_category_reviews_assignment",
        ),
        CheckConstraint(
            "analysis_version >= 1",
            name="ck_bid_device_category_reviews_version",
        ),
        Index("ix_bid_device_category_reviews_analysis", "analysis_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    analysis_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "bid_device_category_classification_analyses.id", ondelete="CASCADE"
        ),
        nullable=False,
    )
    run_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey("bid_device_category_classification_runs.id", ondelete="RESTRICT"),
    )
    analysis_version: Mapped[int] = mapped_column(Integer, nullable=False)
    decision: Mapped[str] = mapped_column(String(DEVICE_CATEGORY_DECISION_MAX_LENGTH), nullable=False)
    category_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("product_categories.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
