"""在类别特征表中保存由定义和五类语义确定性生成的综合画像。

修订版本：20260820_18
基于版本：20260819_17
创建时间：2026-08-20
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260820_18"
down_revision: str | Sequence[str] | None = "20260819_17"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


FEATURE_TABLE_NAME = "product_category_features"
CATEGORY_TABLE_NAME = "product_categories"
CATEGORY_EMBEDDING_TABLE_NAME = "product_category_embeddings"
FEATURE_TYPE_CONSTRAINT_NAME = "ck_product_category_features_type"
BASE_FEATURE_ASPECT_SQL_VALUES = "'功能', '用途', '适用场景', '适用对象', '核心技术'"
FEATURE_ASPECT_SQL_VALUES = (
    "'功能', '用途', '适用场景', '适用对象', '核心技术', '综合画像'"
)
BASE_FEATURE_ASPECT_CHECK_SQL = f"aspect IN ({BASE_FEATURE_ASPECT_SQL_VALUES})"
FEATURE_ASPECT_CHECK_SQL = f"aspect IN ({FEATURE_ASPECT_SQL_VALUES})"
COMPOSITE_ASPECT = "综合画像"
COMPOSITE_ID_NAMESPACE = "category-composite-profile:"
REQUIRED_BASE_ASPECT_COUNT = 5
EMBEDDING_GENERATION_INCREMENT = 1


# 只处理定义非空且恰有五类当前语义的 Category。NOT_DONE 的不完整资料不能被猜测补齐。
# md5 文本仅用于生成不依赖数据库扩展的稳定 UUID 主键，不承担安全或内容校验用途。
BACKFILL_COMPOSITES_SQL = f"""
WITH complete_categories AS (
    SELECT
        categories.id,
        categories.name,
        categories.definition,
        max(features.content) FILTER (WHERE features.aspect = '功能') AS function_content,
        max(features.content) FILTER (WHERE features.aspect = '用途') AS purpose_content,
        max(features.content) FILTER (WHERE features.aspect = '适用场景') AS scenario_content,
        max(features.content) FILTER (WHERE features.aspect = '适用对象') AS target_content,
        max(features.content) FILTER (WHERE features.aspect = '核心技术') AS technology_content
    FROM {CATEGORY_TABLE_NAME} AS categories
    INNER JOIN {FEATURE_TABLE_NAME} AS features
        ON features.category_id = categories.id
        AND features.aspect IN ({BASE_FEATURE_ASPECT_SQL_VALUES})
    WHERE btrim(categories.definition) <> ''
    GROUP BY categories.id, categories.name, categories.definition
    HAVING COUNT(*) = {REQUIRED_BASE_ASPECT_COUNT}
        AND COUNT(DISTINCT features.aspect) = {REQUIRED_BASE_ASPECT_COUNT}
)
INSERT INTO {FEATURE_TABLE_NAME} (
    id,
    category_id,
    aspect,
    content,
    created_at,
    updated_at
)
SELECT
    md5('{COMPOSITE_ID_NAMESPACE}' || complete_categories.id::text)::uuid,
    complete_categories.id,
    '{COMPOSITE_ASPECT}',
    '类名：' || complete_categories.name
        || E'\n概述：' || complete_categories.definition
        || E'\n5类语义画像：'
        || E'\n功能：\n' || complete_categories.function_content
        || E'\n用途：\n' || complete_categories.purpose_content
        || E'\n适用场景：\n' || complete_categories.scenario_content
        || E'\n适用对象：\n' || complete_categories.target_content
        || E'\n核心技术：\n' || complete_categories.technology_content,
    CURRENT_TIMESTAMP,
    CURRENT_TIMESTAMP
FROM complete_categories;
""".strip()

DELETE_COMPOSITES_SQL = (
    f"DELETE FROM {FEATURE_TABLE_NAME} WHERE aspect = '{COMPOSITE_ASPECT}';"
)

# 综合画像原文格式改变后，旧 PostgreSQL 元数据不能再声明 ES 投影为当前版本。
INVALIDATE_VECTORS_SQL = f"DELETE FROM {CATEGORY_EMBEDDING_TABLE_NAME};"

RESET_CATEGORY_EMBEDDING_SQL = f"""
UPDATE {CATEGORY_TABLE_NAME}
SET embedding_generation = embedding_generation + {EMBEDDING_GENERATION_INCREMENT},
    embedding_status = 'NOT_DONE',
    embedding_error_code = NULL,
    embedding_lease_owner = NULL,
    embedding_lease_until = NULL,
    updated_at = CURRENT_TIMESTAMP;
""".strip()


def _replace_feature_constraint(condition: str) -> None:
    """先移除旧 CHECK，再建立与目标应用版本一致的方面约束。"""
    op.drop_constraint(
        FEATURE_TYPE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        type_="check",
    )
    op.create_check_constraint(
        FEATURE_TYPE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        condition,
    )


def _invalidate_category_vectors() -> None:
    """在同一 PostgreSQL 事务内删除元数据并阻止旧租约写回。"""
    op.execute(sa.text(INVALIDATE_VECTORS_SQL))
    op.execute(sa.text(RESET_CATEGORY_EMBEDDING_SQL))


def upgrade() -> None:
    """允许第六类记录、回填完整 Category，并使旧综合向量全部失效。"""
    _replace_feature_constraint(FEATURE_ASPECT_CHECK_SQL)
    op.execute(sa.text(BACKFILL_COMPOSITES_SQL))
    _invalidate_category_vectors()


def downgrade() -> None:
    """删除派生画像后恢复五类约束；旧格式向量仍需重新生成。"""
    op.execute(sa.text(DELETE_COMPOSITES_SQL))
    _replace_feature_constraint(BASE_FEATURE_ASPECT_CHECK_SQL)
    _invalidate_category_vectors()
