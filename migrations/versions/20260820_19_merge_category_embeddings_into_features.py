"""将类别向量生成元数据并入对应的类别特征行。

修订版本：20260820_19
基于版本：20260820_18
创建时间：2026-08-20
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260820_19"
down_revision: str | Sequence[str] | None = "20260820_18"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


FEATURE_TABLE_NAME = "product_category_features"
CATEGORY_TABLE_NAME = "product_categories"
EMBEDDING_TABLE_NAME = "product_category_embeddings"
EMBEDDING_TYPE_INDEX_NAME = "ix_product_category_embeddings_type"
EMBEDDING_METADATA_ALL_OR_NONE_CONSTRAINT_NAME = (
    "ck_product_category_features_embedding_metadata_all_or_none"
)
EMBEDDING_HASH_CONSTRAINT_NAME = (
    "ck_product_category_features_embedding_hash_length"
)
EMBEDDING_MODEL_CONSTRAINT_NAME = "ck_product_category_features_embedding_model"
EMBEDDING_DIMENSION_CONSTRAINT_NAME = (
    "ck_product_category_features_embedding_dimension"
)
SOURCE_HASH_LENGTH = 64
EMBEDDING_MODEL_NAME_MAX_LENGTH = 128
EMBEDDING_VECTOR_TYPE_MAX_LENGTH = 24
EMBEDDING_MODEL_NAME = "text-embedding-v4"
EMBEDDING_DIMENSION = 1024
EMBEDDING_GENERATION_INCREMENT = 1
EMBEDDING_VECTOR_TYPE_SQL_VALUES = (
    "'功能', '用途', '适用场景', '适用对象', '核心技术', '综合画像'"
)


EMBEDDING_METADATA_COLUMNS = (
    sa.Column("embedding_source_hash", sa.CHAR(length=SOURCE_HASH_LENGTH), nullable=True),
    sa.Column(
        "embedding_model_name",
        sa.String(length=EMBEDDING_MODEL_NAME_MAX_LENGTH),
        nullable=True,
    ),
    sa.Column("embedding_dimension", sa.SmallInteger(), nullable=True),
)

RESET_EMBEDDINGS_SQL = f"""
UPDATE {CATEGORY_TABLE_NAME}
SET embedding_generation = embedding_generation + {EMBEDDING_GENERATION_INCREMENT},
    embedding_status = 'NOT_DONE',
    embedding_error_code = NULL,
    embedding_lease_owner = NULL,
    embedding_lease_until = NULL,
    updated_at = CURRENT_TIMESTAMP;
""".strip()


def _create_feature_embedding_constraints() -> None:
    """约束异步生成元数据只能整组为空或整组有效。"""
    op.create_check_constraint(
        EMBEDDING_METADATA_ALL_OR_NONE_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        "(embedding_source_hash IS NULL "
        "AND embedding_model_name IS NULL "
        "AND embedding_dimension IS NULL) OR "
        "(embedding_source_hash IS NOT NULL "
        "AND embedding_model_name IS NOT NULL "
        "AND embedding_dimension IS NOT NULL)",
    )
    op.create_check_constraint(
        EMBEDDING_HASH_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        "embedding_source_hash IS NULL OR "
        f"char_length(embedding_source_hash) = {SOURCE_HASH_LENGTH}",
    )
    op.create_check_constraint(
        EMBEDDING_MODEL_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        "embedding_model_name IS NULL OR "
        f"embedding_model_name = '{EMBEDDING_MODEL_NAME}'",
    )
    op.create_check_constraint(
        EMBEDDING_DIMENSION_CONSTRAINT_NAME,
        FEATURE_TABLE_NAME,
        "embedding_dimension IS NULL OR "
        f"embedding_dimension = {EMBEDDING_DIMENSION}",
    )


def _drop_feature_embedding_constraints() -> None:
    """按明确名称删除融合列所依赖的全部 CHECK。"""
    for constraint_name in (
        EMBEDDING_DIMENSION_CONSTRAINT_NAME,
        EMBEDDING_MODEL_CONSTRAINT_NAME,
        EMBEDDING_HASH_CONSTRAINT_NAME,
        EMBEDDING_METADATA_ALL_OR_NONE_CONSTRAINT_NAME,
    ):
        op.drop_constraint(
            constraint_name,
            FEATURE_TABLE_NAME,
            type_="check",
        )


def _create_legacy_embedding_table() -> None:
    """仅恢复旧结构；向量元数据可重建，因此不伪造历史记录。"""
    op.create_table(
        EMBEDDING_TABLE_NAME,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column(
            "vector_type",
            sa.String(length=EMBEDDING_VECTOR_TYPE_MAX_LENGTH),
            nullable=False,
        ),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("source_hash", sa.CHAR(length=SOURCE_HASH_LENGTH), nullable=False),
        sa.Column(
            "model_name",
            sa.String(length=EMBEDDING_MODEL_NAME_MAX_LENGTH),
            nullable=False,
        ),
        sa.Column("dimension", sa.SmallInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"vector_type IN ({EMBEDDING_VECTOR_TYPE_SQL_VALUES})",
            name="ck_product_category_embeddings_type",
        ),
        sa.CheckConstraint(
            f"model_name = '{EMBEDDING_MODEL_NAME}'",
            name="ck_product_category_embeddings_model",
        ),
        sa.CheckConstraint(
            f"dimension = {EMBEDDING_DIMENSION}",
            name="ck_product_category_embeddings_dimension",
        ),
        sa.CheckConstraint(
            f"char_length(source_hash) = {SOURCE_HASH_LENGTH}",
            name="ck_product_category_embeddings_hash_length",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            [f"{CATEGORY_TABLE_NAME}.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "category_id",
            "vector_type",
            name="uq_product_category_embeddings_category_type",
        ),
    )
    op.create_index(
        EMBEDDING_TYPE_INDEX_NAME,
        EMBEDDING_TABLE_NAME,
        ["vector_type"],
    )


def upgrade() -> None:
    """增加融合元数据列、删除旧表，并使所有 ES 类别投影重新生成。"""
    for column in EMBEDDING_METADATA_COLUMNS:
        op.add_column(FEATURE_TABLE_NAME, column)
    _create_feature_embedding_constraints()
    op.drop_index(EMBEDDING_TYPE_INDEX_NAME, table_name=EMBEDDING_TABLE_NAME)
    op.drop_table(EMBEDDING_TABLE_NAME)
    op.execute(sa.text(RESET_EMBEDDINGS_SQL))


def downgrade() -> None:
    """恢复空的旧元数据表，移除融合列，并再次使 ES 投影失效。"""
    _create_legacy_embedding_table()
    _drop_feature_embedding_constraints()
    for column in reversed(EMBEDDING_METADATA_COLUMNS):
        op.drop_column(FEATURE_TABLE_NAME, column.name)
    op.execute(sa.text(RESET_EMBEDDINGS_SQL))
