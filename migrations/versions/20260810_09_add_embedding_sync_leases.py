"""增加向量同步代次和 Worker 租约。

修订版本：20260810_09
基于版本：20260810_08
创建时间：2026-08-10
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260810_09"
down_revision: str | Sequence[str] | None = "20260810_08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


LEASE_OWNER_MAX_LENGTH = 128


def _add_sync_columns(table_name: str) -> None:
    op.add_column(
        table_name,
        sa.Column(
            "embedding_generation",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )
    op.add_column(
        table_name,
        sa.Column(
            "embedding_lease_owner",
            sa.String(length=LEASE_OWNER_MAX_LENGTH),
            nullable=True,
        ),
    )
    op.add_column(
        table_name,
        sa.Column("embedding_lease_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        f"ck_{table_name}_embedding_generation_positive",
        table_name,
        "embedding_generation >= 1",
    )
    op.create_check_constraint(
        f"ck_{table_name}_embedding_lease_pair",
        table_name,
        "(embedding_lease_owner IS NULL) = (embedding_lease_until IS NULL)",
    )
    op.create_check_constraint(
        f"ck_{table_name}_embedding_lease_dirty",
        table_name,
        "embedding_lease_owner IS NULL OR embedding_status = 'DIRTY'",
    )
    op.create_index(
        f"ix_{table_name}_embedding_claim",
        table_name,
        ["embedding_status", "embedding_lease_until", "updated_at"],
    )


def upgrade() -> None:
    """为类别和 Product 语义块增加并发安全的同步领取字段。"""
    op.drop_constraint(
        "ck_product_categories_embedding_status",
        "product_categories",
        type_="check",
    )
    op.create_check_constraint(
        "ck_product_categories_embedding_status",
        "product_categories",
        "embedding_status IN ('DIRTY', 'READY', 'FAILED', 'NOT_APPLICABLE')",
    )
    _add_sync_columns("product_categories")
    _add_sync_columns("product_semantic_texts")


def _drop_sync_columns(table_name: str) -> None:
    op.drop_index(f"ix_{table_name}_embedding_claim", table_name=table_name)
    op.drop_constraint(
        f"ck_{table_name}_embedding_lease_dirty", table_name, type_="check"
    )
    op.drop_constraint(
        f"ck_{table_name}_embedding_lease_pair", table_name, type_="check"
    )
    op.drop_constraint(
        f"ck_{table_name}_embedding_generation_positive", table_name, type_="check"
    )
    op.drop_column(table_name, "embedding_lease_until")
    op.drop_column(table_name, "embedding_lease_owner")
    op.drop_column(table_name, "embedding_generation")


def downgrade() -> None:
    """删除租约字段，并把不可索引状态安全恢复为 DIRTY。"""
    op.execute(
        sa.text(
            "UPDATE product_categories SET embedding_status = 'DIRTY' "
            "WHERE embedding_status = 'NOT_APPLICABLE'"
        )
    )
    _drop_sync_columns("product_semantic_texts")
    _drop_sync_columns("product_categories")
    op.drop_constraint(
        "ck_product_categories_embedding_status",
        "product_categories",
        type_="check",
    )
    op.create_check_constraint(
        "ck_product_categories_embedding_status",
        "product_categories",
        "embedding_status IN ('DIRTY', 'READY', 'FAILED')",
    )
