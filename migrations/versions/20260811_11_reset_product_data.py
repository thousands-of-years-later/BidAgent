"""清空产品文档链路，并允许产品暂不关联类别。

修订版本：20260811_11
基于版本：20260810_10
创建时间：2026-08-11
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260811_11"
down_revision: str | Sequence[str] | None = "20260810_10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


PRODUCT_CATEGORY_PAIR_CONDITION = (
    "(category_id IS NULL AND category_level IS NULL) OR "
    "(category_id IS NOT NULL AND category_level IS NOT NULL)"
)


def upgrade() -> None:
    """删除不可继续兼容的历史产品数据，再放宽未分类产品的字段约束。"""
    # 分析、审核与派生知识使用 RESTRICT 外键，必须严格按子表到父表的顺序删除。
    for table_name in (
        "product_document_model_scope_analyses",
        "product_document_human_reviews",
        "product_document_analysis_steps",
        "product_semantic_texts",
        "product_specifications",
        "products",
        "product_document_scope_analyses",
        "ori_documents",
    ):
        op.execute(sa.text(f"DELETE FROM {table_name}"))

    op.drop_constraint(
        "fk_products_category_level_two",
        "products",
        type_="foreignkey",
    )
    op.drop_constraint(
        "ck_products_category_level_two",
        "products",
        type_="check",
    )
    op.alter_column(
        "products",
        "category_id",
        existing_type=sa.Uuid(),
        nullable=True,
    )
    op.alter_column(
        "products",
        "category_level",
        existing_type=sa.SmallInteger(),
        nullable=True,
    )
    op.create_check_constraint(
        "ck_products_category_assignment_pair",
        "products",
        PRODUCT_CATEGORY_PAIR_CONDITION,
    )
    op.create_foreign_key(
        "fk_products_category_assignment",
        "products",
        "product_categories",
        ["category_id", "category_level"],
        ["id", "category_level"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    """仅在产品表仍为空时恢复旧结构；被删除的数据无法由迁移重建。"""
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM products) THEN
                    RAISE EXCEPTION
                        'cannot downgrade product category reset while products exist';
                END IF;
            END
            $$
            """
        )
    )
    op.drop_constraint(
        "fk_products_category_assignment",
        "products",
        type_="foreignkey",
    )
    op.drop_constraint(
        "ck_products_category_assignment_pair",
        "products",
        type_="check",
    )
    op.alter_column(
        "products",
        "category_level",
        existing_type=sa.SmallInteger(),
        nullable=False,
    )
    op.alter_column(
        "products",
        "category_id",
        existing_type=sa.Uuid(),
        nullable=False,
    )
    op.create_check_constraint(
        "ck_products_category_level_two",
        "products",
        "category_level = 2",
    )
    op.create_foreign_key(
        "fk_products_category_level_two",
        "products",
        "product_categories",
        ["category_id", "category_level"],
        ["id", "category_level"],
        ondelete="RESTRICT",
    )
