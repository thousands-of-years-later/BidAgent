"""删除类别主表中不再使用的示例 JSON 字段。

修订版本：20260819_14
基于版本：20260811_13
创建时间：2026-08-19
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260819_14"
down_revision: str | Sequence[str] | None = "20260811_13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


CATEGORY_TABLE_NAME = "product_categories"
EXAMPLES_COLUMN_NAME = "examples"
EXAMPLES_OBJECT_CONSTRAINT_NAME = "ck_product_categories_examples_object"
EMPTY_EXAMPLES_JSON_SQL = "'{}'::jsonb"
EXAMPLES_OBJECT_CHECK_SQL = "jsonb_typeof(examples) = 'object'"


def upgrade() -> None:
    """先移除依赖约束，再永久删除不参与类别画像的示例列。"""
    op.drop_constraint(
        EXAMPLES_OBJECT_CONSTRAINT_NAME,
        CATEGORY_TABLE_NAME,
        type_="check",
    )
    op.drop_column(CATEGORY_TABLE_NAME, EXAMPLES_COLUMN_NAME)


def downgrade() -> None:
    """恢复列结构；已删除的历史示例内容只能以空对象替代。"""
    op.add_column(
        CATEGORY_TABLE_NAME,
        sa.Column(
            EXAMPLES_COLUMN_NAME,
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.execute(
        sa.text(
            f"UPDATE {CATEGORY_TABLE_NAME} "
            f"SET {EXAMPLES_COLUMN_NAME} = {EMPTY_EXAMPLES_JSON_SQL}"
        )
    )
    op.alter_column(
        CATEGORY_TABLE_NAME,
        EXAMPLES_COLUMN_NAME,
        nullable=False,
    )
    op.create_check_constraint(
        EXAMPLES_OBJECT_CONSTRAINT_NAME,
        CATEGORY_TABLE_NAME,
        EXAMPLES_OBJECT_CHECK_SQL,
    )
