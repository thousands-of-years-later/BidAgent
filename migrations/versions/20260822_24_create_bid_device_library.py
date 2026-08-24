"""创建招标设备信息库任务、设备与原子事实表。"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260822_24"
down_revision: str | Sequence[str] | None = "20260821_23"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "bid_device_library_extractions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("extraction_path", sa.String(length=32), nullable=True),
        sa.Column("llm_model_name", sa.String(length=128), nullable=True),
        sa.Column("prompt_versions", postgresql.JSONB(), nullable=False),
        sa.Column("review_issues", postgresql.JSONB(), nullable=False),
        sa.Column("failure_stage", sa.String(length=32), nullable=True),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('WAITING_FOR_SECTION','EXTRACTING','COMPLETED',"
            "'NEEDS_HUMAN_REVIEW','FAILED')",
            name="ck_bid_device_library_status",
        ),
        sa.CheckConstraint("version >= 1 AND generation >= 1", name="ck_bid_device_library_versions"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_bid_device_library_attempt"),
        sa.CheckConstraint("(lease_owner IS NULL) = (lease_until IS NULL)", name="ck_bid_device_library_lease_pair"),
        sa.CheckConstraint("(status = 'EXTRACTING') = (lease_owner IS NOT NULL)", name="ck_bid_device_library_extracting_lease"),
        sa.CheckConstraint("(status IN ('COMPLETED','NEEDS_HUMAN_REVIEW')) = (extraction_path IS NOT NULL)", name="ck_bid_device_library_result_path"),
        sa.CheckConstraint("(status = 'FAILED') = (failure_stage IS NOT NULL AND error_code IS NOT NULL)", name="ck_bid_device_library_failure_state"),
        sa.CheckConstraint("extraction_path IS NULL OR extraction_path IN ('TEXT_SEGMENTS','TABLE_FALLBACK')", name="ck_bid_device_library_path"),
        sa.CheckConstraint("failure_stage IS NULL OR failure_stage IN ('ARTIFACT','TYPOGRAPHY','LLM','PERSISTENCE')", name="ck_bid_device_library_failure_stage"),
        sa.CheckConstraint("jsonb_typeof(prompt_versions) = 'object'", name="ck_bid_device_library_prompt_versions"),
        sa.CheckConstraint("jsonb_typeof(review_issues) = 'array' AND ((status = 'NEEDS_HUMAN_REVIEW') = (jsonb_array_length(review_issues) > 0))", name="ck_bid_device_library_review_issues"),
        sa.ForeignKeyConstraint(["document_id"], ["bid_documents.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", name="uq_bid_device_library_document"),
    )
    op.create_index("ix_bid_device_library_claim", "bid_device_library_extractions", ["status", "lease_until"])
    op.create_table(
        "bid_tender_devices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("extraction_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("source_refs", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("btrim(name) <> ''", name="ck_bid_tender_devices_name"),
        sa.CheckConstraint("sequence_no >= 1", name="ck_bid_tender_devices_sequence"),
        sa.CheckConstraint("jsonb_typeof(source_refs) = 'array' AND jsonb_array_length(source_refs) > 0", name="ck_bid_tender_devices_sources"),
        sa.ForeignKeyConstraint(["extraction_id"], ["bid_device_library_extractions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("extraction_id", "name", name="uq_bid_tender_device_name"),
        sa.UniqueConstraint("extraction_id", "sequence_no", name="uq_bid_tender_device_sequence"),
    )
    op.create_table(
        "bid_tender_device_facts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("key_text", sa.String(length=255), nullable=True),
        sa.Column("value_text", sa.Text(), nullable=True),
        sa.Column("statement_text", sa.Text(), nullable=True),
        sa.Column("fact_status", sa.String(length=32), nullable=False),
        sa.Column("extraction_path", sa.String(length=32), nullable=False),
        sa.Column("source_refs", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence_no >= 1", name="ck_bid_tender_device_facts_sequence"),
        sa.CheckConstraint("fact_status IN ('CONFIRMED','CONFLICT')", name="ck_bid_tender_device_fact_status"),
        sa.CheckConstraint("extraction_path IN ('TEXT_SEGMENTS','TABLE_FALLBACK')", name="ck_bid_tender_device_fact_path"),
        sa.CheckConstraint("(kind = 'KEY_VALUE' AND key_text IS NOT NULL AND value_text IS NOT NULL AND statement_text IS NULL) OR (kind = 'STATEMENT' AND key_text IS NULL AND value_text IS NULL AND statement_text IS NOT NULL)", name="ck_bid_tender_device_fact_shape"),
        sa.CheckConstraint("jsonb_typeof(source_refs) = 'array' AND jsonb_array_length(source_refs) > 0", name="ck_bid_tender_device_fact_sources"),
        sa.ForeignKeyConstraint(["device_id"], ["bid_tender_devices.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", "sequence_no", name="uq_bid_tender_device_fact_sequence"),
    )
    op.create_index("ix_bid_tender_device_fact_status", "bid_tender_device_facts", ["device_id", "fact_status"])

    # 所有既有章节任务均幂等补建等待任务；父章节未完成时领取查询不会选中。
    op.execute(
        """
        INSERT INTO bid_device_library_extractions (
            id, document_id, status, prompt_versions,
            review_issues, version, generation, attempt_count, created_at, updated_at
        )
        SELECT gen_random_uuid(), s.document_id, 'WAITING_FOR_SECTION',
               '{}'::jsonb, '[]'::jsonb, 1, 1, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        FROM bid_document_section_analyses AS s
        JOIN bid_documents AS d ON d.id = s.document_id
        WHERE d.document_type = 'TENDER_DOCUMENT'
        ON CONFLICT (document_id) DO NOTHING
        """
    )


def downgrade() -> None:
    op.drop_index("ix_bid_tender_device_fact_status", table_name="bid_tender_device_facts")
    op.drop_table("bid_tender_device_facts")
    op.drop_table("bid_tender_devices")
    op.drop_index("ix_bid_device_library_claim", table_name="bid_device_library_extractions")
    op.drop_table("bid_device_library_extractions")
