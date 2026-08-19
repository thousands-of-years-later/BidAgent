"""将选定类别与产品状态字段收敛为 DONE 和 NOT_DONE。

修订版本：20260819_16
基于版本：20260819_15
创建时间：2026-08-19
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260819_16"
down_revision: str | Sequence[str] | None = "20260819_15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


CATEGORY_TABLE_NAME = "product_categories"
CATEGORY_BOUNDARY_TABLE_NAME = "product_category_boundaries"
PRODUCT_TABLE_NAME = "products"
SEMANTIC_TEXT_TABLE_NAME = "product_semantic_texts"

CATEGORY_STATUS_CONSTRAINT_NAME = "ck_product_categories_status"
CATEGORY_EMBEDDING_STATUS_CONSTRAINT_NAME = "ck_product_categories_embedding_status"
CATEGORY_EMBEDDING_LEASE_CONSTRAINT_NAME = "ck_product_categories_embedding_lease_dirty"
CATEGORY_DEFINITION_CONSTRAINT_NAME = "ck_product_categories_active_definition"
CATEGORY_EMBEDDING_ERROR_STATE_CONSTRAINT_NAME = (
    "ck_product_categories_embedding_error_state"
)
CATEGORY_BOUNDARY_STATUS_CONSTRAINT_NAME = "ck_product_category_boundaries_status"
PRODUCT_STATUS_CONSTRAINT_NAME = "ck_products_status"
PRODUCT_EMBEDDING_STATUS_CONSTRAINT_NAME = "ck_products_embedding_status"
SEMANTIC_EMBEDDING_STATUS_CONSTRAINT_NAME = "ck_product_semantic_texts_embedding_status"
SEMANTIC_EMBEDDING_LEASE_CONSTRAINT_NAME = (
    "ck_product_semantic_texts_embedding_lease_dirty"
)
SEMANTIC_EMBEDDING_STATE_CONSTRAINT_NAME = (
    "ck_product_semantic_texts_embedding_state_fields"
)

CATEGORY_EMBEDDING_ERROR_CODE_COLUMN_NAME = "embedding_error_code"
CATEGORY_EMBEDDING_ERROR_CODE_MAX_LENGTH = 128
CATEGORY_EMBEDDING_PERMANENT_FAILURE_ERROR_CODE = (
    "CATEGORY_EMBEDDING_PERMANENT_FAILURE"
)

DONE_STATUS_VALUE = "DONE"
NOT_DONE_STATUS_VALUE = "NOT_DONE"

CATEGORY_LEGACY_STATUS_VALUES_SQL = "'DRAFT', 'ACTIVE', 'INACTIVE'"
CATEGORY_LEGACY_EMBEDDING_STATUS_VALUES_SQL = (
    "'DIRTY', 'READY', 'FAILED', 'NOT_APPLICABLE'"
)
PRODUCT_LEGACY_EMBEDDING_STATUS_VALUES_SQL = "'DIRTY', 'READY', 'FAILED'"
TWO_VALUE_STATUS_CHECK_SQL = "{column_name} IN ('DONE', 'NOT_DONE')"
CATEGORY_DONE_DEFINITION_CHECK_SQL = "status <> 'DONE' OR btrim(definition) <> ''"
CATEGORY_EMBEDDING_LEASE_CHECK_SQL = (
    "embedding_lease_owner IS NULL OR "
    "(embedding_status = 'NOT_DONE' AND embedding_error_code IS NULL)"
)
CATEGORY_EMBEDDING_ERROR_STATE_CHECK_SQL = (
    "(embedding_status = 'DONE' AND embedding_error_code IS NULL) OR "
    "embedding_status = 'NOT_DONE'"
)
SEMANTIC_EMBEDDING_LEASE_CHECK_SQL = (
    "embedding_lease_owner IS NULL OR "
    "(embedding_status = 'NOT_DONE' AND error_code IS NULL)"
)
SEMANTIC_TWO_VALUE_STATE_CHECK_SQL = (
    "(embedding_status = 'NOT_DONE' AND error_code IS NULL AND embedded_at IS NULL) "
    "OR (embedding_status = 'DONE' AND error_code IS NULL "
    "AND embedded_at IS NOT NULL) "
    "OR (embedding_status = 'NOT_DONE' AND error_code IS NOT NULL "
    "AND embedded_at IS NULL)"
)
SEMANTIC_LEGACY_STATE_CHECK_SQL = (
    "(embedding_status = 'DIRTY' AND error_code IS NULL AND embedded_at IS NULL) "
    "OR (embedding_status = 'READY' AND error_code IS NULL "
    "AND embedded_at IS NOT NULL) "
    "OR (embedding_status = 'FAILED' AND error_code IS NOT NULL "
    "AND embedded_at IS NULL)"
)


def _two_value_status_check(column_name: str) -> str:
    """构建只允许 DONE 与 NOT_DONE 的字段约束。"""
    return TWO_VALUE_STATUS_CHECK_SQL.format(column_name=column_name)


def upgrade() -> None:
    """有损映射旧状态，再建立两值约束与类别永久失败证据字段。"""
    # 状态映射会暂时违反原 CHECK，因此必须先删除所有受影响的旧约束。
    _drop_legacy_constraints()
    op.add_column(
        CATEGORY_TABLE_NAME,
        sa.Column(
            CATEGORY_EMBEDDING_ERROR_CODE_COLUMN_NAME,
            sa.String(length=CATEGORY_EMBEDDING_ERROR_CODE_MAX_LENGTH),
            nullable=True,
        ),
    )

    # ACTIVE/READY 表示完成；非活动、待处理和失败均统一为未完成。
    # NOT_APPLICABLE 已经结束且无需执行向量化，因此映射为完成。
    op.execute(
        sa.text(
            "UPDATE product_categories "
            "SET status = CASE WHEN status = 'ACTIVE' THEN 'DONE' "
            "ELSE 'NOT_DONE' END, "
            "embedding_error_code = CASE "
            "WHEN embedding_status = 'FAILED' "
            "THEN 'CATEGORY_EMBEDDING_PERMANENT_FAILURE' ELSE NULL END, "
            "embedding_status = CASE "
            "WHEN embedding_status IN ('READY', 'NOT_APPLICABLE') THEN 'DONE' "
            "ELSE 'NOT_DONE' END"
        )
    )
    op.execute(
        sa.text(
            "UPDATE product_category_boundaries "
            "SET status = CASE WHEN status = 'ACTIVE' THEN 'DONE' "
            "ELSE 'NOT_DONE' END"
        )
    )
    op.execute(
        sa.text(
            "UPDATE products "
            "SET status = CASE WHEN status = 'ACTIVE' THEN 'DONE' "
            "ELSE 'NOT_DONE' END, "
            "embedding_status = CASE WHEN embedding_status = 'READY' THEN 'DONE' "
            "ELSE 'NOT_DONE' END"
        )
    )
    op.execute(
        sa.text(
            "UPDATE product_semantic_texts "
            "SET embedding_status = CASE WHEN embedding_status = 'READY' THEN 'DONE' "
            "ELSE 'NOT_DONE' END"
        )
    )

    _create_two_value_constraints()


def downgrade() -> None:
    """恢复旧约束；已合并的草稿、停用和不适用差异无法完全复原。"""
    _drop_two_value_constraints()

    # DONE 默认还原为 ACTIVE/READY；NOT_DONE 默认还原为 DRAFT/DIRTY。
    # 错误码存在时仍可还原 FAILED，避免把永久失败伪装成待处理项。
    op.execute(
        sa.text(
            "UPDATE product_categories "
            "SET status = CASE WHEN status = 'DONE' THEN 'ACTIVE' ELSE 'DRAFT' END, "
            "embedding_status = CASE "
            "WHEN embedding_error_code IS NOT NULL THEN 'FAILED' "
            "WHEN embedding_status = 'DONE' THEN 'READY' ELSE 'DIRTY' END"
        )
    )
    op.execute(
        sa.text(
            "UPDATE product_category_boundaries "
            "SET status = CASE WHEN status = 'DONE' THEN 'ACTIVE' ELSE 'DRAFT' END"
        )
    )
    op.execute(
        sa.text(
            "UPDATE products "
            "SET status = CASE WHEN status = 'DONE' THEN 'ACTIVE' ELSE 'DRAFT' END, "
            "embedding_status = CASE WHEN embedding_status = 'DONE' THEN 'READY' "
            "ELSE 'DIRTY' END"
        )
    )
    op.execute(
        sa.text(
            "UPDATE product_semantic_texts "
            "SET embedding_status = CASE "
            "WHEN error_code IS NOT NULL THEN 'FAILED' "
            "WHEN embedding_status = 'DONE' THEN 'READY' ELSE 'DIRTY' END"
        )
    )
    op.drop_column(CATEGORY_TABLE_NAME, CATEGORY_EMBEDDING_ERROR_CODE_COLUMN_NAME)
    _create_legacy_constraints()


def _drop_legacy_constraints() -> None:
    """删除所有引用旧多值状态的约束，避免迁移中间态被拒绝。"""
    for constraint_name, table_name in (
        (CATEGORY_STATUS_CONSTRAINT_NAME, CATEGORY_TABLE_NAME),
        (CATEGORY_EMBEDDING_STATUS_CONSTRAINT_NAME, CATEGORY_TABLE_NAME),
        (CATEGORY_EMBEDDING_LEASE_CONSTRAINT_NAME, CATEGORY_TABLE_NAME),
        (CATEGORY_DEFINITION_CONSTRAINT_NAME, CATEGORY_TABLE_NAME),
        (CATEGORY_BOUNDARY_STATUS_CONSTRAINT_NAME, CATEGORY_BOUNDARY_TABLE_NAME),
        (PRODUCT_STATUS_CONSTRAINT_NAME, PRODUCT_TABLE_NAME),
        (PRODUCT_EMBEDDING_STATUS_CONSTRAINT_NAME, PRODUCT_TABLE_NAME),
        (SEMANTIC_EMBEDDING_STATUS_CONSTRAINT_NAME, SEMANTIC_TEXT_TABLE_NAME),
        (SEMANTIC_EMBEDDING_LEASE_CONSTRAINT_NAME, SEMANTIC_TEXT_TABLE_NAME),
        (SEMANTIC_EMBEDDING_STATE_CONSTRAINT_NAME, SEMANTIC_TEXT_TABLE_NAME),
    ):
        op.drop_constraint(constraint_name, table_name, type_="check")


def _drop_two_value_constraints() -> None:
    """为有损降级暂时移除两值状态和类别错误码约束。"""
    _drop_legacy_constraints()
    op.drop_constraint(
        CATEGORY_EMBEDDING_ERROR_STATE_CONSTRAINT_NAME,
        CATEGORY_TABLE_NAME,
        type_="check",
    )


def _create_two_value_constraints() -> None:
    """建立当前模型对应的两值状态、租约和错误码一致性约束。"""
    for constraint_name, table_name, condition in (
        (
            CATEGORY_STATUS_CONSTRAINT_NAME,
            CATEGORY_TABLE_NAME,
            _two_value_status_check("status"),
        ),
        (
            CATEGORY_EMBEDDING_STATUS_CONSTRAINT_NAME,
            CATEGORY_TABLE_NAME,
            _two_value_status_check("embedding_status"),
        ),
        (
            CATEGORY_EMBEDDING_LEASE_CONSTRAINT_NAME,
            CATEGORY_TABLE_NAME,
            CATEGORY_EMBEDDING_LEASE_CHECK_SQL,
        ),
        (
            CATEGORY_DEFINITION_CONSTRAINT_NAME,
            CATEGORY_TABLE_NAME,
            CATEGORY_DONE_DEFINITION_CHECK_SQL,
        ),
        (
            CATEGORY_EMBEDDING_ERROR_STATE_CONSTRAINT_NAME,
            CATEGORY_TABLE_NAME,
            CATEGORY_EMBEDDING_ERROR_STATE_CHECK_SQL,
        ),
        (
            CATEGORY_BOUNDARY_STATUS_CONSTRAINT_NAME,
            CATEGORY_BOUNDARY_TABLE_NAME,
            _two_value_status_check("status"),
        ),
        (
            PRODUCT_STATUS_CONSTRAINT_NAME,
            PRODUCT_TABLE_NAME,
            _two_value_status_check("status"),
        ),
        (
            PRODUCT_EMBEDDING_STATUS_CONSTRAINT_NAME,
            PRODUCT_TABLE_NAME,
            _two_value_status_check("embedding_status"),
        ),
        (
            SEMANTIC_EMBEDDING_STATUS_CONSTRAINT_NAME,
            SEMANTIC_TEXT_TABLE_NAME,
            _two_value_status_check("embedding_status"),
        ),
        (
            SEMANTIC_EMBEDDING_LEASE_CONSTRAINT_NAME,
            SEMANTIC_TEXT_TABLE_NAME,
            SEMANTIC_EMBEDDING_LEASE_CHECK_SQL,
        ),
        (
            SEMANTIC_EMBEDDING_STATE_CONSTRAINT_NAME,
            SEMANTIC_TEXT_TABLE_NAME,
            SEMANTIC_TWO_VALUE_STATE_CHECK_SQL,
        ),
    ):
        op.create_check_constraint(constraint_name, table_name, condition)


def _create_legacy_constraints() -> None:
    """按迁移前契约重建旧状态约束，供 Alembic 回滚使用。"""
    for constraint_name, table_name, condition in (
        (
            CATEGORY_STATUS_CONSTRAINT_NAME,
            CATEGORY_TABLE_NAME,
            f"status IN ({CATEGORY_LEGACY_STATUS_VALUES_SQL})",
        ),
        (
            CATEGORY_EMBEDDING_STATUS_CONSTRAINT_NAME,
            CATEGORY_TABLE_NAME,
            f"embedding_status IN ({CATEGORY_LEGACY_EMBEDDING_STATUS_VALUES_SQL})",
        ),
        (
            CATEGORY_EMBEDDING_LEASE_CONSTRAINT_NAME,
            CATEGORY_TABLE_NAME,
            "embedding_lease_owner IS NULL OR embedding_status = 'DIRTY'",
        ),
        (
            CATEGORY_DEFINITION_CONSTRAINT_NAME,
            CATEGORY_TABLE_NAME,
            "status <> 'ACTIVE' OR btrim(definition) <> ''",
        ),
        (
            CATEGORY_BOUNDARY_STATUS_CONSTRAINT_NAME,
            CATEGORY_BOUNDARY_TABLE_NAME,
            f"status IN ({CATEGORY_LEGACY_STATUS_VALUES_SQL})",
        ),
        (
            PRODUCT_STATUS_CONSTRAINT_NAME,
            PRODUCT_TABLE_NAME,
            f"status IN ({CATEGORY_LEGACY_STATUS_VALUES_SQL})",
        ),
        (
            PRODUCT_EMBEDDING_STATUS_CONSTRAINT_NAME,
            PRODUCT_TABLE_NAME,
            f"embedding_status IN ({PRODUCT_LEGACY_EMBEDDING_STATUS_VALUES_SQL})",
        ),
        (
            SEMANTIC_EMBEDDING_STATUS_CONSTRAINT_NAME,
            SEMANTIC_TEXT_TABLE_NAME,
            f"embedding_status IN ({PRODUCT_LEGACY_EMBEDDING_STATUS_VALUES_SQL})",
        ),
        (
            SEMANTIC_EMBEDDING_LEASE_CONSTRAINT_NAME,
            SEMANTIC_TEXT_TABLE_NAME,
            "embedding_lease_owner IS NULL OR embedding_status = 'DIRTY'",
        ),
        (
            SEMANTIC_EMBEDDING_STATE_CONSTRAINT_NAME,
            SEMANTIC_TEXT_TABLE_NAME,
            SEMANTIC_LEGACY_STATE_CHECK_SQL,
        ),
    ):
        op.create_check_constraint(constraint_name, table_name, condition)
