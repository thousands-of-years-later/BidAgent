"""将类别多条特征收敛为每类语义方面一条完整内容。

修订版本：20260819_17
基于版本：20260819_16
创建时间：2026-08-19
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260819_17"
down_revision: str | Sequence[str] | None = "20260819_16"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


FEATURE_TABLE_NAME = "product_category_features"
CATEGORY_TABLE_NAME = "product_categories"
CATEGORY_EMBEDDING_TABLE_NAME = "product_category_embeddings"
FEATURE_TYPE_COLUMN_NAME = "feature_type"
ASPECT_COLUMN_NAME = "aspect"
FEATURE_TEXT_COLUMN_NAME = "feature_text"
DESCRIPTION_COLUMN_NAME = "description"
CONTENT_COLUMN_NAME = "content"
CATEGORY_FEATURE_TYPE_CONSTRAINT_NAME = "ck_product_category_features_type"
CONTENT_NON_BLANK_CONSTRAINT_NAME = "ck_product_category_features_content_non_blank"
FEATURE_UNIQUE_CONSTRAINT_NAME = "uq_product_category_features_category_aspect"
LEGACY_FEATURE_UNIQUE_CONSTRAINT_NAME = "uq_product_category_features_text"
FEATURE_INDEX_NAME = "ix_product_category_features_category_aspect"
LEGACY_FEATURE_INDEX_NAME = "ix_product_category_features_category_type"
SEMANTIC_ASPECT_SQL_VALUES = "'功能', '用途', '适用场景', '适用对象', '核心技术'"
SEMANTIC_ASPECT_CHECK_SQL = f"{ASPECT_COLUMN_NAME} IN ({SEMANTIC_ASPECT_SQL_VALUES})"
CONTENT_NON_BLANK_CHECK_SQL = f"btrim({CONTENT_COLUMN_NAME}) <> ''"
EMBEDDING_GENERATION_INCREMENT = 1


# 每个类别必须完整拥有五类旧语义；不完整历史数据不能被猜测或补齐。
PRECONDITION_SQL = """
DO $$
BEGIN
    IF EXISTS (
        SELECT categories.id
        FROM product_categories AS categories
        LEFT JOIN product_category_features AS features
            ON features.category_id = categories.id
        GROUP BY categories.id
        HAVING COUNT(DISTINCT feature_type) <> 5
            OR COUNT(*) FILTER (WHERE btrim(features.feature_text) = '') > 0
    ) THEN
        RAISE EXCEPTION
            'cannot collapse category semantics: every category requires five non-blank aspects';
    END IF;
END
$$;
"""

# 固定按 C 排序和 UUID 打破并列，生成可复现的 1.、2. 编号内容并保留任意非空描述。
COLLAPSE_CONTENT_SQL = """
WITH ranked AS (
    SELECT
        id,
        category_id,
        feature_type,
        feature_text,
        description,
        row_number() OVER (
            PARTITION BY category_id, feature_type
            ORDER BY btrim(feature_text) COLLATE "C", id
        ) AS row_number
    FROM product_category_features
), aggregated AS (
    SELECT
        category_id,
        feature_type,
        string_agg(
            row_number || '.' || btrim(feature_text)
            || CASE
                WHEN NULLIF(btrim(description), '') IS NULL THEN ''
                ELSE '：' || btrim(description)
            END,
            E'\\n' ORDER BY row_number
        ) AS content
    FROM ranked
    GROUP BY category_id, feature_type
), keepers AS (
    SELECT id, category_id, feature_type
    FROM ranked
    WHERE row_number = 1
)
UPDATE product_category_features AS features
SET content = aggregated.content,
    updated_at = CURRENT_TIMESTAMP
FROM aggregated
INNER JOIN keepers
    ON keepers.category_id = aggregated.category_id
    AND keepers.feature_type = aggregated.feature_type
WHERE features.id = keepers.id;
"""

DELETE_REDUNDANT_SEMANTICS_SQL = """
DELETE FROM product_category_features
WHERE content IS NULL;
"""

# 类别向量原文现已纳入 description，旧元数据与代次都不能继续代表当前语义。
INVALIDATE_VECTORS_SQL = f"DELETE FROM {CATEGORY_EMBEDDING_TABLE_NAME};"

RESET_CATEGORY_EMBEDDING_SQL = f"""
UPDATE {CATEGORY_TABLE_NAME}
SET embedding_generation = embedding_generation + {EMBEDDING_GENERATION_INCREMENT},
    embedding_status = 'NOT_DONE',
    embedding_error_code = NULL,
    embedding_lease_owner = NULL,
    embedding_lease_until = NULL,
    updated_at = CURRENT_TIMESTAMP;
"""

# 原始拆分边界已不可恢复；降级仅把完整文本保留为旧 feature_text，绝不伪造 description。
DOWNGRADE_DATA_SQL = """
UPDATE product_category_features
SET feature_text = content,
    description = NULL;
"""


def upgrade() -> None:
    """在同一迁移事务中校验、聚合、收紧唯一约束并使旧类别向量失效。"""
    op.execute(sa.text(PRECONDITION_SQL))
    op.add_column(
        FEATURE_TABLE_NAME,
        sa.Column(CONTENT_COLUMN_NAME, sa.Text(), nullable=True),
    )
    op.execute(sa.text(COLLAPSE_CONTENT_SQL))
    op.execute(sa.text(DELETE_REDUNDANT_SEMANTICS_SQL))
    op.drop_constraint(
        LEGACY_FEATURE_UNIQUE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        type_="unique",
    )
    op.drop_index(LEGACY_FEATURE_INDEX_NAME, table_name=FEATURE_TABLE_NAME)
    op.alter_column(
        FEATURE_TABLE_NAME,
        FEATURE_TYPE_COLUMN_NAME,
        new_column_name=ASPECT_COLUMN_NAME,
    )
    op.alter_column(FEATURE_TABLE_NAME, CONTENT_COLUMN_NAME, nullable=False)
    op.drop_column(FEATURE_TABLE_NAME, FEATURE_TEXT_COLUMN_NAME)
    op.drop_column(FEATURE_TABLE_NAME, DESCRIPTION_COLUMN_NAME)
    op.drop_constraint(
        CATEGORY_FEATURE_TYPE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        type_="check",
    )
    op.create_check_constraint(
        CATEGORY_FEATURE_TYPE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        SEMANTIC_ASPECT_CHECK_SQL,
    )
    op.create_check_constraint(
        CONTENT_NON_BLANK_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        CONTENT_NON_BLANK_CHECK_SQL,
    )
    op.create_unique_constraint(
        FEATURE_UNIQUE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        ("category_id", ASPECT_COLUMN_NAME),
    )
    op.create_index(
        FEATURE_INDEX_NAME,
        FEATURE_TABLE_NAME,
        ("category_id", ASPECT_COLUMN_NAME),
    )
    op.execute(sa.text(INVALIDATE_VECTORS_SQL))
    op.execute(sa.text(RESET_CATEGORY_EMBEDDING_SQL))


def downgrade() -> None:
    """恢复旧结构并保留融合后的完整内容，不伪造已删除的描述边界。"""
    op.drop_index(FEATURE_INDEX_NAME, table_name=FEATURE_TABLE_NAME)
    op.drop_constraint(
        FEATURE_UNIQUE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        type_="unique",
    )
    op.drop_constraint(
        CONTENT_NON_BLANK_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        type_="check",
    )
    op.drop_constraint(
        CATEGORY_FEATURE_TYPE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        type_="check",
    )
    op.add_column(
        FEATURE_TABLE_NAME,
        sa.Column(FEATURE_TEXT_COLUMN_NAME, sa.Text(), nullable=True),
    )
    op.add_column(
        FEATURE_TABLE_NAME,
        sa.Column(DESCRIPTION_COLUMN_NAME, sa.Text(), nullable=True),
    )
    op.execute(sa.text(DOWNGRADE_DATA_SQL))
    op.alter_column(FEATURE_TABLE_NAME, FEATURE_TEXT_COLUMN_NAME, nullable=False)
    op.drop_column(FEATURE_TABLE_NAME, CONTENT_COLUMN_NAME)
    op.alter_column(
        FEATURE_TABLE_NAME,
        ASPECT_COLUMN_NAME,
        new_column_name=FEATURE_TYPE_COLUMN_NAME,
    )
    op.create_check_constraint(
        CATEGORY_FEATURE_TYPE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        f"{FEATURE_TYPE_COLUMN_NAME} IN ({SEMANTIC_ASPECT_SQL_VALUES})",
    )
    op.create_unique_constraint(
        LEGACY_FEATURE_UNIQUE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        ("category_id", FEATURE_TYPE_COLUMN_NAME, FEATURE_TEXT_COLUMN_NAME),
    )
    op.create_index(
        LEGACY_FEATURE_INDEX_NAME,
        FEATURE_TABLE_NAME,
        ("category_id", FEATURE_TYPE_COLUMN_NAME),
    )
