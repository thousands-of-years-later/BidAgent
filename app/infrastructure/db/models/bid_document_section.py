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

from app.domain.bid_document_section import (
    BidDocumentSectionAnalysisStatus,
    BidDocumentSectionFailureStage,
)
from app.infrastructure.db.base import Base
from app.shared.constants import OBJECT_KEY_MAX_LENGTH


ANALYSIS_STATUS_MAX_LENGTH = 32
FAILURE_STAGE_MAX_LENGTH = 32
SECTION_IDENTIFIER_MAX_LENGTH = 128
ERROR_CODE_MAX_LENGTH = 128
WORKER_ID_MAX_LENGTH = 128
MODEL_NAME_MAX_LENGTH = 128
PROMPT_VERSION_MAX_LENGTH = 32
STATUS_SQL_VALUES = ", ".join(
    f"'{status.value}'" for status in BidDocumentSectionAnalysisStatus
)
FAILURE_STAGE_SQL_VALUES = ", ".join(
    f"'{stage.value}'" for stage in BidDocumentSectionFailureStage
)


class BidDocumentSectionAnalysisModel(Base):
    """每份招标文件唯一的设备参数章节异步任务。"""

    __tablename__ = "bid_document_section_analyses"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({STATUS_SQL_VALUES})",
            name="ck_bid_document_section_analysis_status",
        ),
        CheckConstraint(
            "failure_stage IS NULL "
            f"OR failure_stage IN ({FAILURE_STAGE_SQL_VALUES})",
            name="ck_bid_document_section_failure_stage",
        ),
        CheckConstraint(
            "(status = 'COMPLETED' AND selected_section_identifier IS NOT NULL) "
            "OR (status <> 'COMPLETED' AND selected_section_identifier IS NULL)",
            name="ck_bid_document_section_result_matches_status",
        ),
        CheckConstraint("version >= 1", name="ck_bid_document_section_version_positive"),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_bid_document_section_attempt_non_negative",
        ),
        CheckConstraint(
            "page_count IS NULL OR page_count >= 0",
            name="ck_bid_document_section_page_count_non_negative",
        ),
        UniqueConstraint(
            "document_id",
            name="uq_bid_document_section_analysis_document",
        ),
        Index("ix_bid_document_section_analysis_claim", "status", "lease_until"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    document_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_documents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(ANALYSIS_STATUS_MAX_LENGTH), nullable=False)
    selected_section_identifier: Mapped[str | None] = mapped_column(
        String(SECTION_IDENTIFIER_MAX_LENGTH),
        nullable=True,
    )
    candidates: Mapped[list[dict[str, str]]] = mapped_column(JSONB, nullable=False)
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
    llm_model_name: Mapped[str | None] = mapped_column(
        String(MODEL_NAME_MAX_LENGTH), nullable=True
    )
    prompt_version: Mapped[str | None] = mapped_column(
        String(PROMPT_VERSION_MAX_LENGTH), nullable=True
    )
    failure_stage: Mapped[str | None] = mapped_column(
        String(FAILURE_STAGE_MAX_LENGTH), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(
        String(ERROR_CODE_MAX_LENGTH), nullable=True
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

