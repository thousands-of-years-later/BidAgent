"""创建产品文档范围分析、步骤证据和人工审核表。

修订版本：20260804_02
基于版本：20260802_01
创建时间：2026-08-04 16:00:00
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260804_02"
down_revision: str | Sequence[str] | None = "20260802_01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


ANALYSIS_STATUSES = (
    "QUEUED",
    "TITLE_ANALYZING",
    "PARSING",
    "FIRST_10_ANALYZING",
    "FIRST_20_ANALYZING",
    "NEEDS_HUMAN_REVIEW",
    "COMPLETED",
    "FAILED",
)
DECISIONS = ("SINGLE", "MULTIPLE", "UNKNOWN")
STAGES = ("DOCUMENT_TITLE", "FIRST_10_PAGES", "FIRST_20_PAGES", "HUMAN_REVIEW")


def _sql_values(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.create_table(
        "product_document_scope_analyses",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("machine_decision", sa.String(length=16), nullable=False),
        sa.Column("final_decision", sa.String(length=16), nullable=False),
        sa.Column("products", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("source_stage", sa.String(length=32), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("middle_json_object_key", sa.String(length=512), nullable=True),
        sa.Column("content_list_object_key", sa.String(length=512), nullable=True),
        sa.Column("document_ir_object_key", sa.String(length=512), nullable=True),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"status IN ({_sql_values(ANALYSIS_STATUSES)})",
            name="ck_product_scope_analysis_status",
        ),
        sa.CheckConstraint(
            f"machine_decision IN ({_sql_values(DECISIONS)})",
            name="ck_product_scope_machine_decision",
        ),
        sa.CheckConstraint(
            f"final_decision IN ({_sql_values(DECISIONS)})",
            name="ck_product_scope_final_decision",
        ),
        sa.CheckConstraint("version >= 1", name="ck_product_scope_version_positive"),
        sa.CheckConstraint(
            "attempt_count >= 0", name="ck_product_scope_attempt_count_non_negative"
        ),
        sa.ForeignKeyConstraint(
            ["document_id"], ["ori_documents.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", name="uq_product_scope_analysis_document"),
    )
    op.create_index(
        "ix_product_scope_analysis_claim",
        "product_document_scope_analyses",
        ["status", "lease_until"],
        unique=False,
    )
    op.create_table(
        "product_document_analysis_steps",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(length=32), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column(
            "candidate_block_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("output_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"stage IN ({_sql_values(STAGES)})", name="ck_product_scope_step_stage"
        ),
        sa.CheckConstraint(
            f"decision IN ({_sql_values(DECISIONS)})",
            name="ck_product_scope_step_decision",
        ),
        sa.CheckConstraint("attempt_number >= 1", name="ck_product_scope_step_attempt"),
        sa.ForeignKeyConstraint(
            ["analysis_id"],
            ["product_document_scope_analyses.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "analysis_id",
            "stage",
            "attempt_number",
            name="uq_product_scope_step_attempt",
        ),
    )
    op.create_table(
        "product_document_human_reviews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("products", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "decision IN ('SINGLE', 'MULTIPLE')",
            name="ck_product_scope_review_decision",
        ),
        sa.ForeignKeyConstraint(
            ["analysis_id"],
            ["product_document_scope_analyses.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("product_document_human_reviews")
    op.drop_table("product_document_analysis_steps")
    op.drop_index(
        "ix_product_scope_analysis_claim",
        table_name="product_document_scope_analyses",
    )
    op.drop_table("product_document_scope_analyses")
