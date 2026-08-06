"""创建多型号文档逐块适用范围后续任务表。

修订版本：20260806_05
基于版本：20260804_04
创建时间：2026-08-06
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260806_05"
down_revision: str | Sequence[str] | None = "20260804_04"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TABLE_NAME = "product_document_model_scope_analyses"


def upgrade() -> None:
    op.create_table(
        TABLE_NAME,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("product_scope_analysis_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "models", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("result_object_key", sa.String(length=512), nullable=True),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'ANALYZING', 'COMPLETED', 'FAILED')",
            name="ck_product_model_scope_status",
        ),
        sa.CheckConstraint(
            "jsonb_array_length(models) >= 2",
            name="ck_product_model_scope_models_multiple",
        ),
        sa.CheckConstraint(
            "version >= 1", name="ck_product_model_scope_version_positive"
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name="ck_product_model_scope_attempt_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["product_scope_analysis_id"],
            ["product_document_scope_analyses.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "product_scope_analysis_id",
            name="uq_product_model_scope_parent_analysis",
        ),
    )
    op.create_index(
        "ix_product_model_scope_claim",
        TABLE_NAME,
        ["status", "lease_until"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_product_model_scope_claim", table_name=TABLE_NAME)
    op.drop_table(TABLE_NAME)
