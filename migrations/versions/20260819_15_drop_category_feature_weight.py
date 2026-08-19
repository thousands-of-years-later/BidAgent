"""删除类别语义特征不再参与业务的权重字段。

修订版本：20260819_15
基于版本：20260819_14
创建时间：2026-08-19
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260819_15"
down_revision: str | Sequence[str] | None = "20260819_14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


FEATURE_TABLE_NAME = "product_category_features"
WEIGHT_COLUMN_NAME = "weight"
SEMANTIC_WEIGHT_CONSTRAINT_NAME = "ck_product_category_features_semantic_weight"
WEIGHT_PRECISION = 6
WEIGHT_SCALE = 3
SEMANTIC_WEIGHT_CHECK_SQL = (
    f"{WEIGHT_COLUMN_NAME} IS NULL OR "
    f"({WEIGHT_COLUMN_NAME} > 0 AND {WEIGHT_COLUMN_NAME} <= 1)"
)


def upgrade() -> None:
    """先删除唯一依赖权重列的约束，再永久删除包含历史权重的列。"""
    op.drop_constraint(
        SEMANTIC_WEIGHT_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        type_="check",
    )
    op.drop_column(FEATURE_TABLE_NAME, WEIGHT_COLUMN_NAME)


def downgrade() -> None:
    """恢复空的字段结构和约束，已删除的历史权重不能被迁移伪造。"""
    op.add_column(
        FEATURE_TABLE_NAME,
        sa.Column(
            WEIGHT_COLUMN_NAME,
            sa.Numeric(precision=WEIGHT_PRECISION, scale=WEIGHT_SCALE),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        SEMANTIC_WEIGHT_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        SEMANTIC_WEIGHT_CHECK_SQL,
    )
