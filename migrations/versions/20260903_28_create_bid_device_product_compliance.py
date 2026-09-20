"""创建按设备与同类别产品逐要求匹配的当前状态和审计历史。

修订版本：20260903_28
基于版本：20260903_27
创建时间：2026-09-03
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260903_28"
down_revision: str | Sequence[str] | None = "20260903_27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


ANALYSIS_TABLE = "bid_device_product_compliance_analyses"
TASK_TABLE = "bid_device_product_tasks"
RUN_TABLE = "bid_device_product_compliance_runs"
RESULT_TABLE = "bid_device_product_requirement_results"
STEP_TABLE = "bid_device_product_compliance_steps"
REVIEW_TABLE = "bid_device_product_compliance_reviews"


def upgrade() -> None:
    op.create_table(
        ANALYSIS_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=False),
        sa.Column("passing_product_ids", postgresql.JSONB(), nullable=False),
        sa.Column("device_input_fingerprint", sa.CHAR(length=64), nullable=False),
        sa.Column("product_scope_fingerprint", sa.CHAR(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("failure_stage", sa.String(length=32), nullable=True),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('QUEUED','RUNNING','NEEDS_HUMAN_REVIEW','COMPLETED','FAILED','STALE')", name="ck_bid_device_product_compliance_status"),
        sa.CheckConstraint("verdict IN ('PASS','FAIL','UNKNOWN')", name="ck_bid_device_product_compliance_verdict"),
        sa.CheckConstraint("version >= 1", name="ck_bid_device_product_compliance_version"),
        sa.CheckConstraint("generation >= 1", name="ck_bid_device_product_compliance_generation"),
        sa.CheckConstraint("device_input_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_bid_device_product_compliance_device_fingerprint"),
        sa.CheckConstraint("product_scope_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_bid_device_product_compliance_product_fingerprint"),
        sa.CheckConstraint("jsonb_typeof(passing_product_ids) = 'array'", name="ck_bid_device_product_compliance_passing_ids"),
        sa.CheckConstraint("failure_stage IS NULL OR failure_stage IN ('SNAPSHOT','RETRIEVAL','EMBEDDING','RERANK','AGENT','UNIT_CONVERSION','PERSISTENCE')", name="ck_bid_device_product_compliance_failure_stage"),
        sa.CheckConstraint("(status = 'FAILED') = (failure_stage IS NOT NULL AND error_code IS NOT NULL)", name="ck_bid_device_product_compliance_failure_state"),
        sa.ForeignKeyConstraint(["document_id"], ["bid_documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["device_id"], ["bid_tender_devices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["category_id"], ["product_categories.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_id", name="uq_bid_device_product_compliance_device"),
    )
    op.create_index("ix_bid_device_product_compliance_document", ANALYSIS_TABLE, ["document_id", "updated_at"])

    op.create_table(
        TASK_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("run_count", sa.Integer(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_stage", sa.String(length=32), nullable=True),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('QUEUED','RUNNING','NEEDS_HUMAN_REVIEW','COMPLETED','FAILED')", name="ck_bid_device_product_tasks_status"),
        sa.CheckConstraint("verdict IN ('PASS','FAIL','UNKNOWN')", name="ck_bid_device_product_tasks_verdict"),
        sa.CheckConstraint("version >= 1", name="ck_bid_device_product_tasks_version"),
        sa.CheckConstraint("generation >= 1", name="ck_bid_device_product_tasks_generation"),
        sa.CheckConstraint("run_count >= 0", name="ck_bid_device_product_tasks_run_count"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_bid_device_product_tasks_attempt_count"),
        sa.CheckConstraint("(lease_owner IS NULL) = (lease_until IS NULL)", name="ck_bid_device_product_tasks_lease_pair"),
        sa.CheckConstraint("lease_owner IS NULL OR status = 'RUNNING'", name="ck_bid_device_product_tasks_lease_running"),
        sa.CheckConstraint("failure_stage IS NULL OR failure_stage IN ('SNAPSHOT','RETRIEVAL','EMBEDDING','RERANK','AGENT','UNIT_CONVERSION','PERSISTENCE')", name="ck_bid_device_product_tasks_failure_stage"),
        sa.CheckConstraint("(status = 'FAILED') = (failure_stage IS NOT NULL AND error_code IS NOT NULL)", name="ck_bid_device_product_tasks_failure_state"),
        sa.ForeignKeyConstraint(["analysis_id"], [f"{ANALYSIS_TABLE}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("analysis_id", "product_id", name="uq_bid_device_product_tasks_product"),
    )
    op.create_index("ix_bid_device_product_tasks_claim", TASK_TABLE, ["status", "lease_until", "updated_at"])

    op.create_table(
        RUN_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("run_number", sa.Integer(), nullable=False),
        sa.Column("input_fingerprint", sa.CHAR(length=64), nullable=False),
        sa.Column("agent_model", sa.String(length=128), nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=False),
        sa.Column("run_data", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("run_number >= 1", name="ck_bid_device_product_runs_number"),
        sa.CheckConstraint("input_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_bid_device_product_runs_fingerprint"),
        sa.CheckConstraint("verdict IN ('PASS','FAIL','UNKNOWN')", name="ck_bid_device_product_runs_verdict"),
        sa.CheckConstraint("jsonb_typeof(run_data) = 'object'", name="ck_bid_device_product_runs_data"),
        sa.ForeignKeyConstraint(["task_id"], [f"{TASK_TABLE}.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id", "run_number", name="uq_bid_device_product_runs_number"),
    )
    op.create_index("ix_bid_device_product_runs_task", RUN_TABLE, ["task_id", "run_number"])

    op.create_table(
        RESULT_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("source_run_id", sa.Uuid(), nullable=False),
        sa.Column("fact_id", sa.Uuid(), nullable=False),
        sa.Column("comparison_kind", sa.String(length=24), nullable=False),
        sa.Column("machine_decision", sa.String(length=32), nullable=False),
        sa.Column("final_decision", sa.String(length=32), nullable=False),
        sa.Column("decision_source", sa.String(length=32), nullable=False),
        sa.Column("reason_code", sa.String(length=128), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=True),
        sa.Column("rationale", sa.String(length=4000), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("comparison_kind IN ('NUMERIC','NON_NUMERIC')", name="ck_bid_device_product_results_kind"),
        sa.CheckConstraint("machine_decision IN ('SATISFIED','NOT_SATISFIED','UNKNOWN')", name="ck_bid_device_product_results_machine"),
        sa.CheckConstraint("final_decision IN ('SATISFIED','NOT_SATISFIED','UNKNOWN')", name="ck_bid_device_product_results_final"),
        sa.CheckConstraint("decision_source IN ('MACHINE','HUMAN')", name="ck_bid_device_product_results_source"),
        sa.CheckConstraint("final_decision = 'UNKNOWN' OR evidence IS NOT NULL", name="ck_bid_device_product_results_evidence"),
        sa.ForeignKeyConstraint(["task_id"], [f"{TASK_TABLE}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_run_id"], [f"{RUN_TABLE}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["fact_id"], ["bid_tender_device_facts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id", "fact_id", name="uq_bid_device_product_results_fact"),
    )
    op.create_index("ix_bid_device_product_results_task", RESULT_TABLE, ["task_id", "fact_id"])

    op.create_table(
        STEP_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("fact_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column("rationale", sa.String(length=4000), nullable=False),
        sa.Column("observation_code", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence_no >= 1", name="ck_bid_device_product_steps_sequence"),
        sa.CheckConstraint("action IN ('SEARCH_PRODUCT_EVIDENCE','COMPARE_NUMERIC','COMPARE_NON_NUMERIC','FINISH')", name="ck_bid_device_product_steps_action"),
        sa.ForeignKeyConstraint(["run_id"], [f"{RUN_TABLE}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["fact_id"], ["bid_tender_device_facts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "fact_id", "sequence_no", name="uq_bid_device_product_steps_sequence"),
    )
    op.create_index("ix_bid_device_product_steps_run", STEP_TABLE, ["run_id", "fact_id", "sequence_no"])

    op.create_table(
        REVIEW_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("result_id", sa.Uuid(), nullable=False),
        sa.Column("source_run_id", sa.Uuid(), nullable=False),
        sa.Column("task_version", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("reason_code", sa.String(length=128), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("decision IN ('SATISFIED','NOT_SATISFIED','UNKNOWN')", name="ck_bid_device_product_reviews_decision"),
        sa.CheckConstraint("task_version >= 1", name="ck_bid_device_product_reviews_version"),
        sa.CheckConstraint("decision = 'UNKNOWN' OR evidence IS NOT NULL", name="ck_bid_device_product_reviews_evidence"),
        sa.ForeignKeyConstraint(["result_id"], [f"{RESULT_TABLE}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_run_id"], [f"{RUN_TABLE}.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_bid_device_product_reviews_result", REVIEW_TABLE, ["result_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_bid_device_product_reviews_result", table_name=REVIEW_TABLE)
    op.drop_table(REVIEW_TABLE)
    op.drop_index("ix_bid_device_product_steps_run", table_name=STEP_TABLE)
    op.drop_table(STEP_TABLE)
    op.drop_index("ix_bid_device_product_results_task", table_name=RESULT_TABLE)
    op.drop_table(RESULT_TABLE)
    op.drop_index("ix_bid_device_product_runs_task", table_name=RUN_TABLE)
    op.drop_table(RUN_TABLE)
    op.drop_index("ix_bid_device_product_tasks_claim", table_name=TASK_TABLE)
    op.drop_table(TASK_TABLE)
    op.drop_index("ix_bid_device_product_compliance_document", table_name=ANALYSIS_TABLE)
    op.drop_table(ANALYSIS_TABLE)
