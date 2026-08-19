"""将类别画像特征和向量类型统一为中文。

修订版本：20260811_12
基于版本：20260811_11
创建时间：2026-08-11
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260811_12"
down_revision: str | Sequence[str] | None = "20260811_11"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


FEATURE_TYPE_CONSTRAINT_NAME = "ck_product_category_features_type"
VECTOR_TYPE_CONSTRAINT_NAME = "ck_product_category_embeddings_type"
FEATURE_TABLE_NAME = "product_category_features"
VECTOR_METADATA_TABLE_NAME = "product_category_embeddings"
CATEGORY_TABLE_NAME = "product_categories"
CHINESE_FEATURE_TYPE_CONDITION = (
    "feature_type IN ('用途', '适用场景', '适用对象', '功能', '核心技术')"
)
CHINESE_VECTOR_TYPE_CONDITION = (
    "vector_type IN ('用途', '适用场景', '适用对象', '功能', '核心技术', '综合画像')"
)
LEGACY_FEATURE_TYPE_CONDITION = (
    "feature_type IN ('PURPOSE', 'SCENARIO', 'TARGET_OBJECT', 'FUNCTION', "
    "'TECHNOLOGY')"
)
LEGACY_VECTOR_TYPE_CONDITION = (
    "vector_type IN ('IDENTITY', 'PURPOSE', 'FUNCTION', 'TECHNOLOGY', "
    "'SCENARIO', 'FULL_PROFILE')"
)


def _drop_type_constraints() -> None:
    """先移除旧值域限制，使事务内的数据映射能够执行。"""
    op.drop_constraint(
        FEATURE_TYPE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        type_="check",
    )
    op.drop_constraint(
        VECTOR_TYPE_CONSTRAINT_NAME,
        VECTOR_METADATA_TABLE_NAME,
        type_="check",
    )


def _invalidate_embeddings(required_feature_values_sql: str) -> None:
    """删除可重建元数据并使所有类别使用新代次重新同步外部投影。"""
    op.execute(sa.text(f"DELETE FROM {VECTOR_METADATA_TABLE_NAME}"))
    op.execute(
        sa.text(
            f"""
            UPDATE {CATEGORY_TABLE_NAME} AS c
            SET embedding_status = CASE
                    WHEN c.status = 'ACTIVE'
                     AND EXISTS (
                        SELECT 1
                        FROM (
                            VALUES {required_feature_values_sql}
                        ) AS required_features(feature_type)
                        WHERE NOT EXISTS (
                            SELECT 1
                            FROM {FEATURE_TABLE_NAME} AS f
                            WHERE f.category_id = c.id
                              AND f.feature_type = required_features.feature_type
                        )
                     )
                    THEN 'FAILED'
                    ELSE 'DIRTY'
                END,
                embedding_generation = embedding_generation + 1,
                embedding_lease_owner = NULL,
                embedding_lease_until = NULL,
                updated_at = CURRENT_TIMESTAMP
            """
        )
    )


def _create_type_constraints(
    feature_condition: str,
    vector_condition: str,
) -> None:
    """按目标版本重新建立数据库值域约束。"""
    op.create_check_constraint(
        FEATURE_TYPE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        feature_condition,
    )
    op.create_check_constraint(
        VECTOR_TYPE_CONSTRAINT_NAME,
        VECTOR_METADATA_TABLE_NAME,
        vector_condition,
    )


def upgrade() -> None:
    """原子迁移画像特征值，并使不兼容的六类向量投影全部失效。"""
    _drop_type_constraints()
    op.execute(
        sa.text(
            f"""
            UPDATE {FEATURE_TABLE_NAME}
            SET feature_type = CASE feature_type
                    WHEN 'PURPOSE' THEN '用途'
                    WHEN 'SCENARIO' THEN '适用场景'
                    WHEN 'TARGET_OBJECT' THEN '适用对象'
                    WHEN 'FUNCTION' THEN '功能'
                    WHEN 'TECHNOLOGY' THEN '核心技术'
                    ELSE feature_type
                END
            """
        )
    )
    _invalidate_embeddings(
        "('用途'), ('适用场景'), ('适用对象'), ('功能'), ('核心技术')"
    )
    _create_type_constraints(
        CHINESE_FEATURE_TYPE_CONDITION,
        CHINESE_VECTOR_TYPE_CONDITION,
    )


def downgrade() -> None:
    """恢复旧值域；派生向量无法直接转换，因此清空后按新代次重建。"""
    _drop_type_constraints()
    op.execute(
        sa.text(
            f"""
            UPDATE {FEATURE_TABLE_NAME}
            SET feature_type = CASE feature_type
                    WHEN '用途' THEN 'PURPOSE'
                    WHEN '适用场景' THEN 'SCENARIO'
                    WHEN '适用对象' THEN 'TARGET_OBJECT'
                    WHEN '功能' THEN 'FUNCTION'
                    WHEN '核心技术' THEN 'TECHNOLOGY'
                    ELSE feature_type
                END
            """
        )
    )
    _invalidate_embeddings("('PURPOSE'), ('SCENARIO'), ('FUNCTION'), ('TECHNOLOGY')")
    _create_type_constraints(
        LEGACY_FEATURE_TYPE_CONDITION,
        LEGACY_VECTOR_TYPE_CONDITION,
    )
