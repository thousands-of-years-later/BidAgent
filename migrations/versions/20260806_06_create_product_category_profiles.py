"""创建四张仅保存最新数据的 Category Profile 表。

修订版本：20260806_06
基于版本：20260806_05
创建时间：2026-08-06
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260806_06"
down_revision: str | Sequence[str] | None = "20260806_05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


CATEGORY_EMBEDDING_DIMENSION = 1024


def upgrade() -> None:
    """创建人工类别最新数据及 Elasticsearch 向量元数据表。"""
    op.create_table(
        "product_categories",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("category_level", sa.SmallInteger(), nullable=False),
        sa.Column("definition", sa.Text(), nullable=False),
        sa.Column("keywords", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("search_boost_terms", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("examples", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("embedding_status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'INACTIVE')",
            name="ck_product_categories_status",
        ),
        sa.CheckConstraint(
            "embedding_status IN ('DIRTY', 'READY', 'FAILED')",
            name="ck_product_categories_embedding_status",
        ),
        sa.CheckConstraint("category_level >= 1", name="ck_product_categories_level_positive"),
        sa.CheckConstraint(
            "parent_id IS NULL OR parent_id <> id",
            name="ck_product_categories_parent_not_self",
        ),
        sa.CheckConstraint(
            "status <> 'ACTIVE' OR btrim(definition) <> ''",
            name="ck_product_categories_active_definition",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(examples) = 'object'",
            name="ck_product_categories_examples_object",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"], ["product_categories.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_product_categories_name"),
    )
    op.create_index("ix_product_categories_parent", "product_categories", ["parent_id"])
    op.create_index(
        "ix_product_categories_status_level",
        "product_categories",
        ["status", "category_level"],
    )

    op.create_table(
        "product_category_features",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("feature_type", sa.String(length=32), nullable=False),
        sa.Column("feature_text", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("weight", sa.Numeric(precision=6, scale=3), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "feature_type IN ('PURPOSE', 'SCENARIO', 'TARGET_OBJECT', 'FUNCTION', "
            "'TECHNOLOGY')",
            name="ck_product_category_features_type",
        ),
        sa.CheckConstraint(
            "weight IS NULL OR (weight > 0 AND weight <= 1)",
            name="ck_product_category_features_semantic_weight",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"], ["product_categories.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "category_id",
            "feature_type",
            "feature_text",
            name="uq_product_category_features_text",
        ),
    )
    op.create_index(
        "ix_product_category_features_category_type",
        "product_category_features",
        ["category_id", "feature_type"],
    )

    op.create_table(
        "product_category_boundaries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("category_a_id", sa.Uuid(), nullable=False),
        sa.Column("category_b_id", sa.Uuid(), nullable=False),
        sa.Column("key_difference", sa.Text(), nullable=False),
        sa.Column("shared_features", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("category_a_features", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("category_b_features", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "category_a_id < category_b_id",
            name="ck_product_category_boundaries_canonical_pair",
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'INACTIVE')",
            name="ck_product_category_boundaries_status",
        ),
        sa.ForeignKeyConstraint(
            ["category_a_id"], ["product_categories.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["category_b_id"], ["product_categories.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "category_a_id",
            "category_b_id",
            name="uq_product_category_boundaries_pair",
        ),
    )
    op.create_index(
        "ix_product_category_boundaries_category_a",
        "product_category_boundaries",
        ["category_a_id"],
    )
    op.create_index(
        "ix_product_category_boundaries_category_b",
        "product_category_boundaries",
        ["category_b_id"],
    )

    op.create_table(
        "product_category_embeddings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("vector_type", sa.String(length=24), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("source_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("dimension", sa.SmallInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "vector_type IN ('IDENTITY', 'PURPOSE', 'FUNCTION', 'TECHNOLOGY', "
            "'SCENARIO', 'FULL_PROFILE')",
            name="ck_product_category_embeddings_type",
        ),
        sa.CheckConstraint(
            "model_name = 'qwen3.7-text-embedding'",
            name="ck_product_category_embeddings_model",
        ),
        sa.CheckConstraint(
            f"dimension = {CATEGORY_EMBEDDING_DIMENSION}",
            name="ck_product_category_embeddings_dimension",
        ),
        sa.CheckConstraint(
            "char_length(source_hash) = 64",
            name="ck_product_category_embeddings_hash_length",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"], ["product_categories.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "category_id",
            "vector_type",
            name="uq_product_category_embeddings_category_type",
        ),
    )
    op.create_index(
        "ix_product_category_embeddings_type",
        "product_category_embeddings",
        ["vector_type"],
    )


def downgrade() -> None:
    """删除四张类别画像表；迁移不管理 Elasticsearch 索引或 pgvector 扩展。"""
    op.drop_index(
        "ix_product_category_embeddings_type",
        table_name="product_category_embeddings",
    )
    op.drop_table("product_category_embeddings")
    op.drop_index(
        "ix_product_category_boundaries_category_b",
        table_name="product_category_boundaries",
    )
    op.drop_index(
        "ix_product_category_boundaries_category_a",
        table_name="product_category_boundaries",
    )
    op.drop_table("product_category_boundaries")
    op.drop_index(
        "ix_product_category_features_category_type",
        table_name="product_category_features",
    )
    op.drop_table("product_category_features")
    op.drop_index(
        "ix_product_categories_status_level",
        table_name="product_categories",
    )
    op.drop_index("ix_product_categories_parent", table_name="product_categories")
    op.drop_table("product_categories")
