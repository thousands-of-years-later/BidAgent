"""创建招标文件设备参数章节异步分析表。

修订版本：20260821_23
基于版本：20260820_22
创建时间：2026-08-21
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260821_23"
down_revision: str | Sequence[str] | None = "20260820_22"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TABLE_NAME = "bid_document_section_analyses"
STATUS_MAX_LENGTH = 32
FAILURE_STAGE_MAX_LENGTH = 32
SECTION_IDENTIFIER_MAX_LENGTH = 128
ERROR_CODE_MAX_LENGTH = 128
WORKER_ID_MAX_LENGTH = 128
MODEL_NAME_MAX_LENGTH = 128
PROMPT_VERSION_MAX_LENGTH = 32
OBJECT_KEY_MAX_LENGTH = 512


def upgrade() -> None:
    op.create_table(
        TABLE_NAME,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=STATUS_MAX_LENGTH), nullable=False),
        sa.Column(
            "selected_section_identifier",
            sa.String(length=SECTION_IDENTIFIER_MAX_LENGTH),
            nullable=True,
        ),
        sa.Column(
            "candidates",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("middle_json_object_key", sa.String(length=OBJECT_KEY_MAX_LENGTH), nullable=True),
        sa.Column("content_list_object_key", sa.String(length=OBJECT_KEY_MAX_LENGTH), nullable=True),
        sa.Column("document_ir_object_key", sa.String(length=OBJECT_KEY_MAX_LENGTH), nullable=True),
        sa.Column("llm_model_name", sa.String(length=MODEL_NAME_MAX_LENGTH), nullable=True),
        sa.Column("prompt_version", sa.String(length=PROMPT_VERSION_MAX_LENGTH), nullable=True),
        sa.Column("failure_stage", sa.String(length=FAILURE_STAGE_MAX_LENGTH), nullable=True),
        sa.Column("error_code", sa.String(length=ERROR_CODE_MAX_LENGTH), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=WORKER_ID_MAX_LENGTH), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'PARSING', 'SELECTING', 'COMPLETED', "
            "'NEEDS_HUMAN_REVIEW', 'FAILED')",
            name="ck_bid_document_section_analysis_status",
        ),
        sa.CheckConstraint(
            "failure_stage IS NULL OR failure_stage IN ('PARSER', 'DIRECTORY', 'LLM')",
            name="ck_bid_document_section_failure_stage",
        ),
        sa.CheckConstraint(
            "(status = 'COMPLETED' AND selected_section_identifier IS NOT NULL) "
            "OR (status <> 'COMPLETED' AND selected_section_identifier IS NULL)",
            name="ck_bid_document_section_result_matches_status",
        ),
        sa.CheckConstraint("version >= 1", name="ck_bid_document_section_version_positive"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_bid_document_section_attempt_non_negative"),
        sa.CheckConstraint(
            "page_count IS NULL OR page_count >= 0",
            name="ck_bid_document_section_page_count_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["bid_documents.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "document_id",
            name="uq_bid_document_section_analysis_document",
        ),
    )
    op.create_index(
        "ix_bid_document_section_analysis_claim",
        TABLE_NAME,
        ["status", "lease_until"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_bid_document_section_analysis_claim", table_name=TABLE_NAME)
    op.drop_table(TABLE_NAME)

