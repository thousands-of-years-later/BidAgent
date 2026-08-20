"""创建 Product 七大类分类任务、机器运行及人工复核审计表。

修订版本：20260820_21
基于版本：20260820_20
创建时间：2026-08-20
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260820_21"
down_revision: str | Sequence[str] | None = "20260820_20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


ANALYSIS_TABLE = "product_category_classification_analyses"
RUN_TABLE = "product_category_classification_runs"
REVIEW_TABLE = "product_category_human_reviews"
BACKFILL_SQL = sa.text(
    """
    INSERT INTO product_category_classification_analyses (
        id, product_id, status, machine_decision, machine_category_id,
        final_decision, final_category_id, decision_source, review_reason,
        failure_stage, error_code, version, run_count, attempt_count,
        lease_owner, lease_until, projection_status, created_at, updated_at
    )
    SELECT
        CAST(md5('product-category-classification:' || products.id::text) AS uuid),
        products.id, 'QUEUED', 'UNKNOWN', NULL, 'UNKNOWN', NULL, NULL, NULL,
        NULL, NULL, 1, 0, 0, NULL, NULL, 'DONE', products.created_at, products.updated_at
    FROM products
    ON CONFLICT (product_id) DO NOTHING
    """
)


def upgrade() -> None:
    op.create_table(
        ANALYSIS_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("machine_decision", sa.String(length=16), nullable=False),
        sa.Column("machine_category_id", sa.Uuid(), nullable=True),
        sa.Column("final_decision", sa.String(length=16), nullable=False),
        sa.Column("final_category_id", sa.Uuid(), nullable=True),
        sa.Column("decision_source", sa.String(length=32), nullable=True),
        sa.Column("review_reason", sa.String(length=64), nullable=True),
        sa.Column("failure_stage", sa.String(length=32), nullable=True),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("run_count", sa.Integer(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("projection_status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('QUEUED','RUNNING','NEEDS_HUMAN_REVIEW','COMPLETED','FAILED')", name="ck_product_category_classification_status"),
        sa.CheckConstraint("machine_decision IN ('CATEGORY','OTHER','UNKNOWN')", name="ck_product_category_classification_machine_decision"),
        sa.CheckConstraint("final_decision IN ('CATEGORY','OTHER','UNKNOWN')", name="ck_product_category_classification_final_decision"),
        sa.CheckConstraint("(machine_decision = 'CATEGORY' AND machine_category_id IS NOT NULL) OR (machine_decision = 'UNKNOWN' AND machine_category_id IS NULL)", name="ck_product_category_classification_machine_assignment"),
        sa.CheckConstraint("(final_decision = 'CATEGORY' AND final_category_id IS NOT NULL) OR (final_decision IN ('UNKNOWN','OTHER') AND final_category_id IS NULL)", name="ck_product_category_classification_final_assignment"),
        sa.CheckConstraint("decision_source IS NULL OR decision_source IN ('KNN_TOP1','BOUNDARY_LLM','HUMAN_REVIEW')", name="ck_product_category_classification_source"),
        sa.CheckConstraint("review_reason IS NULL OR review_reason IN ('INCOMPLETE_PRODUCT_PROFILE','LOW_SCORE','MISSING_BOUNDARY','INSUFFICIENT_RAG_EVIDENCE','LLM_UNKNOWN')", name="ck_product_category_classification_review_reason"),
        sa.CheckConstraint("failure_stage IS NULL OR failure_stage IN ('PROFILE_VECTOR_LOAD','CATEGORY_RETRIEVAL','RAG_RETRIEVAL','RERANK','LLM','PROJECTION')", name="ck_product_category_classification_failure_stage"),
        sa.CheckConstraint("projection_status IN ('DONE','NOT_DONE')", name="ck_product_category_classification_projection_status"),
        sa.CheckConstraint("version >= 1", name="ck_product_category_classification_version"),
        sa.CheckConstraint("run_count >= 0", name="ck_product_category_classification_run_count"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_product_category_classification_attempt_count"),
        sa.CheckConstraint("(lease_owner IS NULL) = (lease_until IS NULL)", name="ck_product_category_classification_lease_pair"),
        sa.CheckConstraint("lease_owner IS NULL OR status = 'RUNNING'", name="ck_product_category_classification_lease_running"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["machine_category_id"], ["product_categories.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["final_category_id"], ["product_categories.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("product_id", name="uq_product_category_classification_product"),
    )
    op.create_index("ix_product_category_classification_claim", ANALYSIS_TABLE, ["status", "lease_until", "updated_at"], unique=False)

    op.create_table(
        RUN_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("run_number", sa.Integer(), nullable=False),
        sa.Column("product_profile_generation", sa.Integer(), nullable=False),
        sa.Column("product_profile_fingerprint", sa.CHAR(length=64), nullable=False),
        sa.Column("taxonomy_fingerprint", sa.CHAR(length=64), nullable=False),
        sa.Column("weights", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("score_threshold", sa.Numeric(9, 8), nullable=False),
        sa.Column("ambiguity_margin", sa.Numeric(9, 8), nullable=False),
        sa.Column("scores", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("top1_category_id", sa.Uuid(), nullable=False),
        sa.Column("top1_category_name", sa.String(length=255), nullable=False),
        sa.Column("top1_score", sa.Numeric(9, 8), nullable=False),
        sa.Column("top2_category_id", sa.Uuid(), nullable=False),
        sa.Column("top2_category_name", sa.String(length=255), nullable=False),
        sa.Column("top2_score", sa.Numeric(9, 8), nullable=False),
        sa.Column("score_gap", sa.Numeric(9, 8), nullable=False),
        sa.Column("scoring_route", sa.String(length=32), nullable=False),
        sa.Column("boundary_id", sa.Uuid(), nullable=True),
        sa.Column("boundary_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("rag_evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("llm_decision", sa.String(length=255), nullable=True),
        sa.Column("llm_model", sa.String(length=128), nullable=True),
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
        sa.Column("machine_decision", sa.String(length=16), nullable=False),
        sa.Column("machine_category_id", sa.Uuid(), nullable=True),
        sa.Column("decision_source", sa.String(length=32), nullable=True),
        sa.Column("review_reason", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("run_number >= 1", name="ck_product_category_classification_runs_number"),
        sa.CheckConstraint("product_profile_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_product_category_classification_runs_profile_fingerprint"),
        sa.CheckConstraint("taxonomy_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_product_category_classification_runs_taxonomy_fingerprint"),
        sa.CheckConstraint("jsonb_typeof(weights) = 'object'", name="ck_product_category_classification_runs_weights"),
        sa.CheckConstraint("jsonb_typeof(scores) = 'array'", name="ck_product_category_classification_runs_scores"),
        sa.CheckConstraint("jsonb_typeof(boundary_snapshot) IN ('object','null')", name="ck_product_category_classification_runs_boundary"),
        sa.CheckConstraint("jsonb_typeof(rag_evidence) = 'array'", name="ck_product_category_classification_runs_rag"),
        sa.CheckConstraint("scoring_route IN ('HUMAN_REVIEW_LOW_SCORE','DIRECT_TOP1','BOUNDARY_DISAMBIGUATION')", name="ck_product_category_classification_runs_route"),
        sa.CheckConstraint("machine_decision IN ('CATEGORY','OTHER','UNKNOWN')", name="ck_product_category_classification_runs_decision"),
        sa.CheckConstraint("(machine_decision = 'CATEGORY' AND machine_category_id IS NOT NULL) OR (machine_decision = 'UNKNOWN' AND machine_category_id IS NULL)", name="ck_product_category_classification_runs_assignment"),
        sa.ForeignKeyConstraint(["analysis_id"], [f"{ANALYSIS_TABLE}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["top1_category_id"], ["product_categories.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["top2_category_id"], ["product_categories.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["boundary_id"], ["product_category_boundaries.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["machine_category_id"], ["product_categories.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("analysis_id", "run_number", name="uq_product_category_classification_runs_analysis_number"),
    )
    op.create_index("ix_product_category_classification_runs_analysis", RUN_TABLE, ["analysis_id", "run_number"], unique=False)

    op.create_table(
        REVIEW_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("analysis_version", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("decision IN ('CATEGORY','OTHER')", name="ck_product_category_human_reviews_decision"),
        sa.CheckConstraint("(decision = 'CATEGORY' AND category_id IS NOT NULL) OR (decision = 'OTHER' AND category_id IS NULL)", name="ck_product_category_human_reviews_assignment"),
        sa.CheckConstraint("analysis_version >= 1", name="ck_product_category_human_reviews_version"),
        sa.ForeignKeyConstraint(["analysis_id"], [f"{ANALYSIS_TABLE}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], [f"{RUN_TABLE}.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["category_id"], ["product_categories.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_product_category_human_reviews_analysis", REVIEW_TABLE, ["analysis_id", "created_at"], unique=False)
    op.execute(BACKFILL_SQL)


def downgrade() -> None:
    op.drop_index("ix_product_category_human_reviews_analysis", table_name=REVIEW_TABLE)
    op.drop_table(REVIEW_TABLE)
    op.drop_index("ix_product_category_classification_runs_analysis", table_name=RUN_TABLE)
    op.drop_table(RUN_TABLE)
    op.drop_index("ix_product_category_classification_claim", table_name=ANALYSIS_TABLE)
    op.drop_table(ANALYSIS_TABLE)
