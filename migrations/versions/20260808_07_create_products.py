"""创建文档版本产品、统一语义文本及 KV 参数表。

修订版本：20260808_07
基于版本：20260806_06
创建时间：2026-08-08
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260808_07"
down_revision: str | Sequence[str] | None = "20260806_06"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


PRODUCT_CATEGORY_LEVEL = 2
PRODUCT_EMBEDDING_DIMENSION = 1024
SHA256_HEX_DIGEST_LENGTH = 64
SHA256_SQL_PATTERN = f"^[0-9a-f]{{{SHA256_HEX_DIGEST_LENGTH}}}$"
PRODUCT_NAME_MAX_LENGTH = 255
PRODUCT_MODEL_MAX_LENGTH = 255
OBJECT_KEY_MAX_LENGTH = 512
STATUS_MAX_LENGTH = 16
PRODUCT_SPEC_NAME_MAX_LENGTH = 255
EMBEDDING_MODEL_MAX_LENGTH = 128
ES_DOCUMENT_ID_MAX_LENGTH = 255
ERROR_CODE_MAX_LENGTH = 128
PRODUCT_EMBEDDING_MODEL = "qwen3.7-text-embedding"


def upgrade() -> None:
    """创建只以原始文档版本作为版本边界的产品知识表。"""
    op.create_unique_constraint(
        "uq_product_categories_id_level",
        "product_categories",
        ["id", "category_level"],
    )

    op.create_table(
        "products",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("category_level", sa.SmallInteger(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=PRODUCT_NAME_MAX_LENGTH), nullable=False),
        sa.Column("model", sa.String(length=PRODUCT_MODEL_MAX_LENGTH), nullable=True),
        sa.Column(
            "source_object_key", sa.String(length=OBJECT_KEY_MAX_LENGTH), nullable=False
        ),
        sa.Column(
            "source_hash", sa.CHAR(length=SHA256_HEX_DIGEST_LENGTH), nullable=False
        ),
        sa.Column("status", sa.String(length=STATUS_MAX_LENGTH), nullable=False),
        sa.Column(
            "embedding_status", sa.String(length=STATUS_MAX_LENGTH), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"category_level = {PRODUCT_CATEGORY_LEVEL}",
            name="ck_products_category_level_two",
        ),
        sa.CheckConstraint(
            "btrim(name) <> ''",
            name="ck_products_name_non_blank",
        ),
        sa.CheckConstraint(
            "model IS NULL OR btrim(model) <> ''",
            name="ck_products_model_null_or_non_blank",
        ),
        sa.CheckConstraint(
            "btrim(source_object_key) <> ''",
            name="ck_products_source_object_key_non_blank",
        ),
        sa.CheckConstraint(
            f"source_hash ~ '{SHA256_SQL_PATTERN}'",
            name="ck_products_source_hash_sha256",
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'INACTIVE')",
            name="ck_products_status",
        ),
        sa.CheckConstraint(
            "embedding_status IN ('DIRTY', 'READY', 'FAILED')",
            name="ck_products_embedding_status",
        ),
        sa.ForeignKeyConstraint(
            ["category_id", "category_level"],
            ["product_categories.id", "product_categories.category_level"],
            ondelete="RESTRICT",
            name="fk_products_category_level_two",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["ori_documents.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_products_category_status",
        "products",
        ["category_id", "status"],
    )
    op.create_index("ix_products_document", "products", ["document_id"])
    op.create_index(
        "uq_products_document_name_without_model",
        "products",
        ["document_id", "name"],
        unique=True,
        postgresql_where=sa.text("model IS NULL"),
    )
    op.create_index(
        "uq_products_document_name_model",
        "products",
        ["document_id", "name", "model"],
        unique=True,
        postgresql_where=sa.text("model IS NOT NULL"),
    )

    op.create_table(
        "product_semantic_texts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("semantic_text", sa.Text(), nullable=False),
        sa.Column(
            "source_hash", sa.CHAR(length=SHA256_HEX_DIGEST_LENGTH), nullable=False
        ),
        sa.Column(
            "source_refs",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        # 该序号是产品最终语义块的一基连续顺序，合并和拆分完成后重新编号。
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column(
            "embedding_model",
            sa.String(length=EMBEDDING_MODEL_MAX_LENGTH),
            nullable=False,
        ),
        sa.Column("embedding_dimension", sa.SmallInteger(), nullable=False),
        sa.Column(
            "es_document_id", sa.String(length=ES_DOCUMENT_ID_MAX_LENGTH), nullable=False
        ),
        sa.Column(
            "embedding_status", sa.String(length=STATUS_MAX_LENGTH), nullable=False
        ),
        sa.Column("error_code", sa.String(length=ERROR_CODE_MAX_LENGTH), nullable=True),
        sa.Column("embedded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "btrim(semantic_text) <> ''",
            name="ck_product_semantic_texts_non_blank",
        ),
        sa.CheckConstraint(
            f"source_hash ~ '{SHA256_SQL_PATTERN}'",
            name="ck_product_semantic_texts_source_hash_sha256",
        ),
        sa.CheckConstraint(
            "CASE WHEN jsonb_typeof(source_refs) = 'array' "
            "THEN jsonb_array_length(source_refs) > 0 ELSE FALSE END",
            name="ck_product_semantic_texts_source_refs_non_empty_array",
        ),
        sa.CheckConstraint(
            "sequence_no >= 1",
            name="ck_product_semantic_texts_sequence_positive",
        ),
        sa.CheckConstraint(
            f"embedding_model = '{PRODUCT_EMBEDDING_MODEL}'",
            name="ck_product_semantic_texts_embedding_model",
        ),
        sa.CheckConstraint(
            f"embedding_dimension = {PRODUCT_EMBEDDING_DIMENSION}",
            name="ck_product_semantic_texts_embedding_dimension",
        ),
        sa.CheckConstraint(
            "embedding_status IN ('DIRTY', 'READY', 'FAILED')",
            name="ck_product_semantic_texts_embedding_status",
        ),
        sa.CheckConstraint(
            "(embedding_status = 'DIRTY' AND error_code IS NULL AND embedded_at IS NULL) "
            "OR (embedding_status = 'READY' AND error_code IS NULL "
            "AND embedded_at IS NOT NULL) "
            "OR (embedding_status = 'FAILED' AND error_code IS NOT NULL "
            "AND embedded_at IS NULL)",
            name="ck_product_semantic_texts_embedding_state_fields",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"], ["products.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "product_id",
            "sequence_no",
            name="uq_product_semantic_texts_product_document_sequence",
        ),
        sa.UniqueConstraint(
            "es_document_id",
            name="uq_product_semantic_texts_es_document",
        ),
    )
    op.create_index(
        "ix_product_semantic_texts_product_status",
        "product_semantic_texts",
        ["product_id", "embedding_status"],
    )
    op.create_index(
        "ix_product_semantic_texts_embedding_status",
        "product_semantic_texts",
        ["embedding_status"],
    )

    op.create_table(
        "product_specifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column(
            "spec_name", sa.String(length=PRODUCT_SPEC_NAME_MAX_LENGTH), nullable=False
        ),
        sa.Column("value_text", sa.Text(), nullable=True),
        sa.Column(
            "value_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("fact_status", sa.String(length=STATUS_MAX_LENGTH), nullable=False),
        sa.Column(
            "source_refs",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "btrim(spec_name) <> ''",
            name="ck_product_specifications_name_non_blank",
        ),
        sa.CheckConstraint(
            "value_text IS NOT NULL OR value_json IS NOT NULL",
            name="ck_product_specifications_value_present",
        ),
        sa.CheckConstraint(
            "fact_status IN ('CONFIRMED', 'CONFLICT', 'UNKNOWN')",
            name="ck_product_specifications_fact_status",
        ),
        sa.CheckConstraint(
            "CASE WHEN jsonb_typeof(source_refs) = 'array' "
            "THEN jsonb_array_length(source_refs) > 0 ELSE FALSE END",
            name="ck_product_specifications_source_refs_non_empty_array",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"], ["products.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_product_specifications_product_name",
        "product_specifications",
        ["product_id", "spec_name"],
    )
    op.create_index(
        "ix_product_specifications_product_status",
        "product_specifications",
        ["product_id", "fact_status"],
    )


def downgrade() -> None:
    """删除产品知识表并恢复类别表原有唯一约束集合。"""
    op.drop_index(
        "ix_product_specifications_product_status",
        table_name="product_specifications",
    )
    op.drop_index(
        "ix_product_specifications_product_name",
        table_name="product_specifications",
    )
    op.drop_table("product_specifications")
    op.drop_index(
        "ix_product_semantic_texts_embedding_status",
        table_name="product_semantic_texts",
    )
    op.drop_index(
        "ix_product_semantic_texts_product_status",
        table_name="product_semantic_texts",
    )
    op.drop_table("product_semantic_texts")
    op.drop_index("uq_products_document_name_model", table_name="products")
    op.drop_index("uq_products_document_name_without_model", table_name="products")
    op.drop_index("ix_products_document", table_name="products")
    op.drop_index("ix_products_category_status", table_name="products")
    op.drop_table("products")
    op.drop_constraint(
        "uq_product_categories_id_level",
        "product_categories",
        type_="unique",
    )
