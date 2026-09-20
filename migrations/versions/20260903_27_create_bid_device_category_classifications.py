"""创建设备名称、稀疏 KNN 与 LLM 消歧分类任务。

修订版本：20260903_27
基于版本：20260824_26
创建时间：2026-09-03
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260903_27"
down_revision: str | Sequence[str] | None = "20260824_26"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


ANALYSIS_TABLE = "bid_device_category_classification_analyses"
RUN_TABLE = "bid_device_category_classification_runs"
REVIEW_TABLE = "bid_device_category_human_reviews"


def upgrade() -> None:
    op.create_table(
        ANALYSIS_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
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
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("run_count", sa.Integer(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('QUEUED','RUNNING','NEEDS_HUMAN_REVIEW','COMPLETED','FAILED')",
            name="ck_bid_device_category_status",
        ),
        sa.CheckConstraint(
            "machine_decision IN ('CATEGORY','UNKNOWN')",
            name="ck_bid_device_category_machine_decision",
        ),
        sa.CheckConstraint(
            "final_decision IN ('CATEGORY','OTHER','UNKNOWN')",
            name="ck_bid_device_category_final_decision",
        ),
        sa.CheckConstraint(
            "(machine_decision = 'CATEGORY' AND machine_category_id IS NOT NULL) OR "
            "(machine_decision = 'UNKNOWN' AND machine_category_id IS NULL)",
            name="ck_bid_device_category_machine_assignment",
        ),
        sa.CheckConstraint(
            "(final_decision = 'CATEGORY' AND final_category_id IS NOT NULL) OR "
            "(final_decision IN ('OTHER','UNKNOWN') AND final_category_id IS NULL)",
            name="ck_bid_device_category_final_assignment",
        ),
        sa.CheckConstraint(
            "decision_source IS NULL OR decision_source IN "
            "('NAME_MATCH','KNN_TOP1','LLM_DISAMBIGUATION','HUMAN_REVIEW')",
            name="ck_bid_device_category_source",
        ),
        sa.CheckConstraint(
            "review_reason IS NULL OR review_reason IN "
            "('NO_SEMANTIC_FEATURE','LOW_SCORE','INSUFFICIENT_EVIDENCE',"
            "'CONFLICTING_SEMANTICS','LLM_UNKNOWN')",
            name="ck_bid_device_category_review_reason",
        ),
        sa.CheckConstraint(
            "failure_stage IS NULL OR failure_stage IN "
            "('FEATURE_MAPPING','EMBEDDING','CATEGORY_RETRIEVAL','LLM','PERSISTENCE')",
            name="ck_bid_device_category_failure_stage",
        ),
        sa.CheckConstraint("version >= 1", name="ck_bid_device_category_version"),
        sa.CheckConstraint("generation >= 1", name="ck_bid_device_category_generation"),
        sa.CheckConstraint("run_count >= 0", name="ck_bid_device_category_run_count"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_bid_device_category_attempt_count"),
        sa.CheckConstraint(
            "(lease_owner IS NULL) = (lease_until IS NULL)",
            name="ck_bid_device_category_lease_pair",
        ),
        sa.CheckConstraint(
            "lease_owner IS NULL OR status = 'RUNNING'",
            name="ck_bid_device_category_lease_running",
        ),
        sa.CheckConstraint(
            "(status = 'FAILED') = (failure_stage IS NOT NULL AND error_code IS NOT NULL)",
            name="ck_bid_device_category_failure_state",
        ),
        sa.ForeignKeyConstraint(
            ["device_id"], ["bid_tender_devices.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["machine_category_id"], ["product_categories.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["final_category_id"], ["product_categories.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", name="uq_bid_device_category_device"),
    )
    op.create_index(
        "ix_bid_device_category_claim",
        ANALYSIS_TABLE,
        ["status", "lease_until", "updated_at"],
        unique=False,
    )

    op.create_table(
        RUN_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("run_number", sa.Integer(), nullable=False),
        sa.Column("device_input_fingerprint", sa.CHAR(length=64), nullable=False),
        sa.Column("taxonomy_fingerprint", sa.CHAR(length=64), nullable=False),
        sa.Column(
            "run_data",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("run_number >= 1", name="ck_bid_device_category_runs_number"),
        sa.CheckConstraint(
            "device_input_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_bid_device_category_runs_input_fingerprint",
        ),
        sa.CheckConstraint(
            "taxonomy_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_bid_device_category_runs_taxonomy_fingerprint",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(run_data) = 'object'",
            name="ck_bid_device_category_runs_data",
        ),
        sa.ForeignKeyConstraint(
            ["analysis_id"], [f"{ANALYSIS_TABLE}.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "analysis_id",
            "run_number",
            name="uq_bid_device_category_runs_analysis_number",
        ),
    )
    op.create_index(
        "ix_bid_device_category_runs_analysis",
        RUN_TABLE,
        ["analysis_id", "run_number"],
        unique=False,
    )

    op.create_table(
        REVIEW_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("analysis_version", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "decision IN ('CATEGORY','OTHER')",
            name="ck_bid_device_category_reviews_decision",
        ),
        sa.CheckConstraint(
            "(decision = 'CATEGORY' AND category_id IS NOT NULL) OR "
            "(decision = 'OTHER' AND category_id IS NULL)",
            name="ck_bid_device_category_reviews_assignment",
        ),
        sa.CheckConstraint(
            "analysis_version >= 1",
            name="ck_bid_device_category_reviews_version",
        ),
        sa.ForeignKeyConstraint(
            ["analysis_id"], [f"{ANALYSIS_TABLE}.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], [f"{RUN_TABLE}.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["category_id"], ["product_categories.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_bid_device_category_reviews_analysis",
        REVIEW_TABLE,
        ["analysis_id", "created_at"],
        unique=False,
    )

    op.execute(
        sa.text(
            """
            INSERT INTO bid_device_category_classification_analyses (
                id, device_id, status, machine_decision, machine_category_id,
                final_decision, final_category_id, decision_source, review_reason,
                failure_stage, error_code, version, generation, run_count,
                attempt_count, lease_owner, lease_until, created_at, updated_at
            )
            SELECT
                CAST(md5('bid-device-category:' || id::text) AS uuid),
                id, 'QUEUED', 'UNKNOWN', NULL, 'UNKNOWN', NULL, NULL, NULL,
                NULL, NULL, 1, 1, 0, 0, NULL, NULL, created_at, updated_at
            FROM bid_tender_devices
            ON CONFLICT (device_id) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    op.drop_index("ix_bid_device_category_reviews_analysis", table_name=REVIEW_TABLE)
    op.drop_table(REVIEW_TABLE)
    op.drop_index("ix_bid_device_category_runs_analysis", table_name=RUN_TABLE)
    op.drop_table(RUN_TABLE)
    op.drop_index("ix_bid_device_category_claim", table_name=ANALYSIS_TABLE)
    op.drop_table(ANALYSIS_TABLE)

