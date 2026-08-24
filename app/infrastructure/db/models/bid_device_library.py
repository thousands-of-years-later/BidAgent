from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base
from app.shared.constants import OBJECT_KEY_MAX_LENGTH


STATUS_LENGTH = 32
PATH_LENGTH = 32
STAGE_LENGTH = 32
ERROR_CODE_LENGTH = 128
WORKER_ID_LENGTH = 128
MODEL_NAME_LENGTH = 128
DEVICE_NAME_LENGTH = 255
FACT_KIND_LENGTH = 32
FACT_STATUS_LENGTH = 32


class BidDeviceLibraryExtractionModel(Base):
    __tablename__ = "bid_device_library_extractions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('QUEUED','WAITING_FOR_SECTION','EXTRACTING','COMPLETED',"
            "'NEEDS_HUMAN_REVIEW','FAILED')",
            name="ck_bid_device_library_status",
        ),
        CheckConstraint("version >= 1 AND generation >= 1", name="ck_bid_device_library_versions"),
        CheckConstraint("attempt_count >= 0", name="ck_bid_device_library_attempt"),
        CheckConstraint(
            "(lease_owner IS NULL) = (lease_until IS NULL)",
            name="ck_bid_device_library_lease_pair",
        ),
        CheckConstraint(
            "(status = 'EXTRACTING') = (lease_owner IS NOT NULL)",
            name="ck_bid_device_library_extracting_lease",
        ),
        CheckConstraint(
            "(status IN ('COMPLETED','NEEDS_HUMAN_REVIEW')) = "
            "(extraction_path IS NOT NULL)",
            name="ck_bid_device_library_result_path",
        ),
        CheckConstraint(
            "(status = 'FAILED') = "
            "(failure_stage IS NOT NULL AND error_code IS NOT NULL)",
            name="ck_bid_device_library_failure_state",
        ),
        CheckConstraint(
            "extraction_path IS NULL OR extraction_path IN "
            "('TEXT_SEGMENTS','TABLE_FALLBACK')",
            name="ck_bid_device_library_path",
        ),
        CheckConstraint(
            "failure_stage IS NULL OR failure_stage IN "
            "('PARSER','ARTIFACT','TYPOGRAPHY','LLM','VISION','PERSISTENCE')",
            name="ck_bid_device_library_failure_stage",
        ),
        CheckConstraint(
            "jsonb_typeof(prompt_versions) = 'object'",
            name="ck_bid_device_library_prompt_versions",
        ),
        CheckConstraint(
            "jsonb_typeof(review_issues) = 'array' AND "
            "((status = 'NEEDS_HUMAN_REVIEW') = "
            "(jsonb_array_length(review_issues) > 0))",
            name="ck_bid_device_library_review_issues",
        ),
        UniqueConstraint("document_id", name="uq_bid_device_library_document"),
        Index("ix_bid_device_library_claim", "status", "lease_until"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    document_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("bid_documents.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(STATUS_LENGTH), nullable=False)
    extraction_path: Mapped[str | None] = mapped_column(String(PATH_LENGTH))
    llm_model_name: Mapped[str | None] = mapped_column(String(MODEL_NAME_LENGTH))
    vision_model_name: Mapped[str | None] = mapped_column(String(MODEL_NAME_LENGTH))
    middle_json_object_key: Mapped[str | None] = mapped_column(
        String(OBJECT_KEY_MAX_LENGTH)
    )
    content_list_object_key: Mapped[str | None] = mapped_column(
        String(OBJECT_KEY_MAX_LENGTH)
    )
    document_ir_object_key: Mapped[str | None] = mapped_column(
        String(OBJECT_KEY_MAX_LENGTH)
    )
    prompt_versions: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False)
    review_issues: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    failure_stage: Mapped[str | None] = mapped_column(String(STAGE_LENGTH))
    error_code: Mapped[str | None] = mapped_column(String(ERROR_CODE_LENGTH))
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(WORKER_ID_LENGTH))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TenderDeviceModel(Base):
    __tablename__ = "bid_tender_devices"
    __table_args__ = (
        CheckConstraint("btrim(name) <> ''", name="ck_bid_tender_devices_name"),
        CheckConstraint("sequence_no >= 1", name="ck_bid_tender_devices_sequence"),
        CheckConstraint(
            "jsonb_typeof(source_refs) = 'array' AND jsonb_array_length(source_refs) > 0",
            name="ck_bid_tender_devices_sources",
        ),
        UniqueConstraint("extraction_id", "name", name="uq_bid_tender_device_name"),
        UniqueConstraint("extraction_id", "sequence_no", name="uq_bid_tender_device_sequence"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    extraction_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("bid_device_library_extractions.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(DEVICE_NAME_LENGTH), nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    source_refs: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TenderDeviceFactModel(Base):
    __tablename__ = "bid_tender_device_facts"
    __table_args__ = (
        CheckConstraint("sequence_no >= 1", name="ck_bid_tender_device_facts_sequence"),
        CheckConstraint(
            "fact_status IN ('CONFIRMED','CONFLICT')",
            name="ck_bid_tender_device_fact_status",
        ),
        CheckConstraint(
            "extraction_path IN ('TEXT_SEGMENTS','TABLE_FALLBACK')",
            name="ck_bid_tender_device_fact_path",
        ),
        CheckConstraint(
            "(kind = 'KEY_VALUE' AND key_text IS NOT NULL AND value_text IS NOT NULL "
            "AND statement_text IS NULL) OR (kind = 'STATEMENT' AND key_text IS NULL "
            "AND value_text IS NULL AND statement_text IS NOT NULL)",
            name="ck_bid_tender_device_fact_shape",
        ),
        CheckConstraint(
            "jsonb_typeof(source_refs) = 'array' AND jsonb_array_length(source_refs) > 0",
            name="ck_bid_tender_device_fact_sources",
        ),
        UniqueConstraint("device_id", "sequence_no", name="uq_bid_tender_device_fact_sequence"),
        Index("ix_bid_tender_device_fact_status", "device_id", "fact_status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    device_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("bid_tender_devices.id", ondelete="CASCADE"), nullable=False
    )
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(FACT_KIND_LENGTH), nullable=False)
    key_text: Mapped[str | None] = mapped_column(String(DEVICE_NAME_LENGTH))
    value_text: Mapped[str | None] = mapped_column(Text)
    statement_text: Mapped[str | None] = mapped_column(Text)
    fact_status: Mapped[str] = mapped_column(String(FACT_STATUS_LENGTH), nullable=False)
    extraction_path: Mapped[str] = mapped_column(String(PATH_LENGTH), nullable=False)
    source_refs: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
