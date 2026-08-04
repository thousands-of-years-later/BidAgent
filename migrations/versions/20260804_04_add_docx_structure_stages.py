"""为 DOCX 结构窗口增加分析阶段，并清理不可信页数。

修订版本：20260804_04
基于版本：20260804_03
创建时间：2026-08-04
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260804_04"
down_revision: str | Sequence[str] | None = "20260804_03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


ANALYSES_TABLE_NAME = "product_document_scope_analyses"
STEPS_TABLE_NAME = "product_document_analysis_steps"
DOCUMENTS_TABLE_NAME = "ori_documents"
ANALYSIS_STATUS_CONSTRAINT_NAME = "ck_product_scope_analysis_status"
STEP_STAGE_CONSTRAINT_NAME = "ck_product_scope_step_stage"
STRUCTURAL_STATUSES = (
    "FIRST_10_STRUCTURE_ANALYZING",
    "FIRST_20_STRUCTURE_ANALYZING",
    "FIRST_30_STRUCTURE_ANALYZING",
)
STRUCTURAL_STAGES = (
    "FIRST_10_STRUCTURE_UNITS",
    "FIRST_20_STRUCTURE_UNITS",
    "FIRST_30_STRUCTURE_UNITS",
)
BASE_STATUSES = (
    "QUEUED",
    "TITLE_ANALYZING",
    "PARSING",
    "FIRST_10_ANALYZING",
    "FIRST_20_ANALYZING",
    "NEEDS_HUMAN_REVIEW",
    "COMPLETED",
    "FAILED",
)
BASE_STAGES = (
    "DOCUMENT_TITLE",
    "FIRST_10_PAGES",
    "FIRST_20_PAGES",
    "HUMAN_REVIEW",
)
DOCX_FORMAT_VALUE = "DOCX"


def _check_sql(column_name: str, values: tuple[str, ...]) -> str:
    quoted_values = ", ".join(f"'{value}'" for value in values)
    return f"{column_name} IN ({quoted_values})"


def upgrade() -> None:
    """允许 DOCX 结构阶段，并删除历史错误页数而不删除原始产物。"""
    op.drop_constraint(
        ANALYSIS_STATUS_CONSTRAINT_NAME,
        ANALYSES_TABLE_NAME,
        type_="check",
    )
    op.create_check_constraint(
        ANALYSIS_STATUS_CONSTRAINT_NAME,
        ANALYSES_TABLE_NAME,
        _check_sql("status", (*BASE_STATUSES, *STRUCTURAL_STATUSES)),
    )
    op.drop_constraint(
        STEP_STAGE_CONSTRAINT_NAME,
        STEPS_TABLE_NAME,
        type_="check",
    )
    op.create_check_constraint(
        STEP_STAGE_CONSTRAINT_NAME,
        STEPS_TABLE_NAME,
        _check_sql("stage", (*BASE_STAGES, *STRUCTURAL_STAGES)),
    )
    op.execute(
        sa.text(
            f"UPDATE {DOCUMENTS_TABLE_NAME} "
            f"SET page_count = NULL WHERE file_format = '{DOCX_FORMAT_VALUE}'"
        )
    )
    op.execute(
        sa.text(
            f"UPDATE {ANALYSES_TABLE_NAME} AS analysis SET page_count = NULL "
            f"FROM {DOCUMENTS_TABLE_NAME} AS document "
            "WHERE analysis.document_id = document.id "
            f"AND document.file_format = '{DOCX_FORMAT_VALUE}'"
        )
    )


def downgrade() -> None:
    """在没有结构阶段历史时恢复旧约束；错误页数不可恢复。"""
    connection = op.get_bind()
    structural_status_count = connection.execute(
        sa.text(
            f"SELECT count(*) FROM {ANALYSES_TABLE_NAME} "
            f"WHERE status IN ({', '.join(repr(value) for value in STRUCTURAL_STATUSES)})"
        )
    ).scalar_one()
    structural_stage_count = connection.execute(
        sa.text(
            f"SELECT count(*) FROM {STEPS_TABLE_NAME} "
            f"WHERE stage IN ({', '.join(repr(value) for value in STRUCTURAL_STAGES)})"
        )
    ).scalar_one()
    if structural_status_count or structural_stage_count:
        raise RuntimeError("Cannot downgrade while DOCX structural stage records exist")

    op.drop_constraint(
        STEP_STAGE_CONSTRAINT_NAME,
        STEPS_TABLE_NAME,
        type_="check",
    )
    op.create_check_constraint(
        STEP_STAGE_CONSTRAINT_NAME,
        STEPS_TABLE_NAME,
        _check_sql("stage", BASE_STAGES),
    )
    op.drop_constraint(
        ANALYSIS_STATUS_CONSTRAINT_NAME,
        ANALYSES_TABLE_NAME,
        type_="check",
    )
    op.create_check_constraint(
        ANALYSIS_STATUS_CONSTRAINT_NAME,
        ANALYSES_TABLE_NAME,
        _check_sql("status", BASE_STATUSES),
    )
