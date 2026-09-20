from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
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

from app.domain.bid_device_product_compliance import (
    ComplianceAgentAction,
    ComplianceAnalysisStatus,
    ComplianceComparisonKind,
    ComplianceDecision,
    ComplianceFailureStage,
    ComplianceProductTaskStatus,
    ComplianceReviewSource,
    DeviceComplianceVerdict,
    ProductComplianceVerdict,
)
from app.infrastructure.db.base import Base
from app.shared.constants import EMBEDDING_LEASE_OWNER_MAX_LENGTH, SHA256_HEX_DIGEST_LENGTH


COMPLIANCE_STATUS_MAX_LENGTH = 32
COMPLIANCE_VERDICT_MAX_LENGTH = 16
COMPLIANCE_DECISION_MAX_LENGTH = 32
COMPLIANCE_KIND_MAX_LENGTH = 24
COMPLIANCE_ACTION_MAX_LENGTH = 40
COMPLIANCE_STAGE_MAX_LENGTH = 32
COMPLIANCE_REASON_MAX_LENGTH = 128
COMPLIANCE_ERROR_MAX_LENGTH = 128
COMPLIANCE_MODEL_MAX_LENGTH = 128
COMPLIANCE_RATIONALE_MAX_LENGTH = 4000


def _sql_values(values: list[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


ANALYSIS_STATUS_VALUES = _sql_values([item.value for item in ComplianceAnalysisStatus])
TASK_STATUS_VALUES = _sql_values([item.value for item in ComplianceProductTaskStatus])
DEVICE_VERDICT_VALUES = _sql_values([item.value for item in DeviceComplianceVerdict])
PRODUCT_VERDICT_VALUES = _sql_values([item.value for item in ProductComplianceVerdict])
DECISION_VALUES = _sql_values([item.value for item in ComplianceDecision])
KIND_VALUES = _sql_values([item.value for item in ComplianceComparisonKind])
ACTION_VALUES = _sql_values([item.value for item in ComplianceAgentAction])
STAGE_VALUES = _sql_values([item.value for item in ComplianceFailureStage])
SOURCE_VALUES = _sql_values([item.value for item in ComplianceReviewSource])
SHA256_SQL_PATTERN = f"^[0-9a-f]{{{SHA256_HEX_DIGEST_LENGTH}}}$"


class BidDeviceProductComplianceAnalysisModel(Base):
    """一台设备最近一次显式启动的产品匹配当前状态。"""

    __tablename__ = "bid_device_product_compliance_analyses"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({ANALYSIS_STATUS_VALUES})",
            name="ck_bid_device_product_compliance_status",
        ),
        CheckConstraint(
            f"verdict IN ({DEVICE_VERDICT_VALUES})",
            name="ck_bid_device_product_compliance_verdict",
        ),
        CheckConstraint("version >= 1", name="ck_bid_device_product_compliance_version"),
        CheckConstraint("generation >= 1", name="ck_bid_device_product_compliance_generation"),
        CheckConstraint(
            f"device_input_fingerprint ~ '{SHA256_SQL_PATTERN}'",
            name="ck_bid_device_product_compliance_device_fingerprint",
        ),
        CheckConstraint(
            f"product_scope_fingerprint ~ '{SHA256_SQL_PATTERN}'",
            name="ck_bid_device_product_compliance_product_fingerprint",
        ),
        CheckConstraint(
            "jsonb_typeof(passing_product_ids) = 'array'",
            name="ck_bid_device_product_compliance_passing_ids",
        ),
        CheckConstraint(
            f"failure_stage IS NULL OR failure_stage IN ({STAGE_VALUES})",
            name="ck_bid_device_product_compliance_failure_stage",
        ),
        CheckConstraint(
            "(status = 'FAILED') = (failure_stage IS NOT NULL AND error_code IS NOT NULL)",
            name="ck_bid_device_product_compliance_failure_state",
        ),
        UniqueConstraint("device_id", name="uq_bid_device_product_compliance_device"),
        Index(
            "ix_bid_device_product_compliance_document",
            "document_id",
            "updated_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    document_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    device_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_tender_devices.id", ondelete="CASCADE"),
        nullable=False,
    )
    category_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(COMPLIANCE_STATUS_MAX_LENGTH), nullable=False)
    verdict: Mapped[str] = mapped_column(String(COMPLIANCE_VERDICT_MAX_LENGTH), nullable=False)
    passing_product_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    device_input_fingerprint: Mapped[str] = mapped_column(CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=False)
    product_scope_fingerprint: Mapped[str] = mapped_column(CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    failure_stage: Mapped[str | None] = mapped_column(String(COMPLIANCE_STAGE_MAX_LENGTH))
    error_code: Mapped[str | None] = mapped_column(String(COMPLIANCE_ERROR_MAX_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BidDeviceProductTaskModel(Base):
    """一个设备批次下一个候选产品的独立可重试租约任务。"""

    __tablename__ = "bid_device_product_tasks"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({TASK_STATUS_VALUES})",
            name="ck_bid_device_product_tasks_status",
        ),
        CheckConstraint(
            f"verdict IN ({PRODUCT_VERDICT_VALUES})",
            name="ck_bid_device_product_tasks_verdict",
        ),
        CheckConstraint("version >= 1", name="ck_bid_device_product_tasks_version"),
        CheckConstraint("generation >= 1", name="ck_bid_device_product_tasks_generation"),
        CheckConstraint("run_count >= 0", name="ck_bid_device_product_tasks_run_count"),
        CheckConstraint("attempt_count >= 0", name="ck_bid_device_product_tasks_attempt_count"),
        CheckConstraint(
            "(lease_owner IS NULL) = (lease_until IS NULL)",
            name="ck_bid_device_product_tasks_lease_pair",
        ),
        CheckConstraint(
            "lease_owner IS NULL OR status = 'RUNNING'",
            name="ck_bid_device_product_tasks_lease_running",
        ),
        CheckConstraint(
            f"failure_stage IS NULL OR failure_stage IN ({STAGE_VALUES})",
            name="ck_bid_device_product_tasks_failure_stage",
        ),
        CheckConstraint(
            "(status = 'FAILED') = (failure_stage IS NOT NULL AND error_code IS NOT NULL)",
            name="ck_bid_device_product_tasks_failure_state",
        ),
        UniqueConstraint("analysis_id", "product_id", name="uq_bid_device_product_tasks_product"),
        Index("ix_bid_device_product_tasks_claim", "status", "lease_until", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    analysis_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_device_product_compliance_analyses.id", ondelete="CASCADE"),
        nullable=False,
    )
    product_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    status: Mapped[str] = mapped_column(String(COMPLIANCE_STATUS_MAX_LENGTH), nullable=False)
    verdict: Mapped[str] = mapped_column(String(COMPLIANCE_VERDICT_MAX_LENGTH), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    run_count: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(EMBEDDING_LEASE_OWNER_MAX_LENGTH))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_stage: Mapped[str | None] = mapped_column(String(COMPLIANCE_STAGE_MAX_LENGTH))
    error_code: Mapped[str | None] = mapped_column(String(COMPLIANCE_ERROR_MAX_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BidDeviceProductComplianceRunModel(Base):
    """每次产品 Agent 运行的不可变输入摘要和完整机器输出。"""

    __tablename__ = "bid_device_product_compliance_runs"
    __table_args__ = (
        CheckConstraint("run_number >= 1", name="ck_bid_device_product_runs_number"),
        CheckConstraint(
            f"input_fingerprint ~ '{SHA256_SQL_PATTERN}'",
            name="ck_bid_device_product_runs_fingerprint",
        ),
        CheckConstraint(
            f"verdict IN ({PRODUCT_VERDICT_VALUES})",
            name="ck_bid_device_product_runs_verdict",
        ),
        CheckConstraint("jsonb_typeof(run_data) = 'object'", name="ck_bid_device_product_runs_data"),
        UniqueConstraint("task_id", "run_number", name="uq_bid_device_product_runs_number"),
        Index("ix_bid_device_product_runs_task", "task_id", "run_number"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    task_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_device_product_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_number: Mapped[int] = mapped_column(Integer, nullable=False)
    input_fingerprint: Mapped[str] = mapped_column(CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=False)
    agent_model: Mapped[str] = mapped_column(String(COMPLIANCE_MODEL_MAX_LENGTH), nullable=False)
    verdict: Mapped[str] = mapped_column(String(COMPLIANCE_VERDICT_MAX_LENGTH), nullable=False)
    run_data: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BidDeviceProductRequirementResultModel(Base):
    """当前要求结论；机器结论不变，final 可由人工复核覆盖。"""

    __tablename__ = "bid_device_product_requirement_results"
    __table_args__ = (
        CheckConstraint(f"comparison_kind IN ({KIND_VALUES})", name="ck_bid_device_product_results_kind"),
        CheckConstraint(f"machine_decision IN ({DECISION_VALUES})", name="ck_bid_device_product_results_machine"),
        CheckConstraint(f"final_decision IN ({DECISION_VALUES})", name="ck_bid_device_product_results_final"),
        CheckConstraint(f"decision_source IN ({SOURCE_VALUES})", name="ck_bid_device_product_results_source"),
        CheckConstraint(
            "final_decision = 'UNKNOWN' OR evidence IS NOT NULL",
            name="ck_bid_device_product_results_evidence",
        ),
        UniqueConstraint("task_id", "fact_id", name="uq_bid_device_product_results_fact"),
        Index("ix_bid_device_product_results_task", "task_id", "fact_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    task_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_device_product_tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_device_product_compliance_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    fact_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_tender_device_facts.id", ondelete="CASCADE"),
        nullable=False,
    )
    comparison_kind: Mapped[str] = mapped_column(String(COMPLIANCE_KIND_MAX_LENGTH), nullable=False)
    machine_decision: Mapped[str] = mapped_column(String(COMPLIANCE_DECISION_MAX_LENGTH), nullable=False)
    final_decision: Mapped[str] = mapped_column(String(COMPLIANCE_DECISION_MAX_LENGTH), nullable=False)
    decision_source: Mapped[str] = mapped_column(String(COMPLIANCE_DECISION_MAX_LENGTH), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(COMPLIANCE_REASON_MAX_LENGTH), nullable=False)
    evidence: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    rationale: Mapped[str] = mapped_column(String(COMPLIANCE_RATIONALE_MAX_LENGTH), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BidDeviceProductComplianceStepModel(Base):
    """不可变 Agent 动作和可信工具观察审计。"""

    __tablename__ = "bid_device_product_compliance_steps"
    __table_args__ = (
        CheckConstraint("sequence_no >= 1", name="ck_bid_device_product_steps_sequence"),
        CheckConstraint(f"action IN ({ACTION_VALUES})", name="ck_bid_device_product_steps_action"),
        UniqueConstraint("run_id", "fact_id", "sequence_no", name="uq_bid_device_product_steps_sequence"),
        Index("ix_bid_device_product_steps_run", "run_id", "fact_id", "sequence_no"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_device_product_compliance_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    fact_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_tender_device_facts.id", ondelete="CASCADE"),
        nullable=False,
    )
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(COMPLIANCE_ACTION_MAX_LENGTH), nullable=False)
    rationale: Mapped[str] = mapped_column(String(COMPLIANCE_RATIONALE_MAX_LENGTH), nullable=False)
    observation_code: Mapped[str] = mapped_column(String(COMPLIANCE_REASON_MAX_LENGTH), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BidDeviceProductComplianceReviewModel(Base):
    """人工逐要求复核的追加式历史。"""

    __tablename__ = "bid_device_product_compliance_reviews"
    __table_args__ = (
        CheckConstraint(f"decision IN ({DECISION_VALUES})", name="ck_bid_device_product_reviews_decision"),
        CheckConstraint("task_version >= 1", name="ck_bid_device_product_reviews_version"),
        CheckConstraint(
            "decision = 'UNKNOWN' OR evidence IS NOT NULL",
            name="ck_bid_device_product_reviews_evidence",
        ),
        Index("ix_bid_device_product_reviews_result", "result_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    result_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_device_product_requirement_results.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_device_product_compliance_runs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    task_version: Mapped[int] = mapped_column(Integer, nullable=False)
    decision: Mapped[str] = mapped_column(String(COMPLIANCE_DECISION_MAX_LENGTH), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(COMPLIANCE_REASON_MAX_LENGTH), nullable=False)
    evidence: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
