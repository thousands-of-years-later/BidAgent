"""创建 Product 六维画像当前数据、证据和向量元数据表。

修订版本：20260811_13
基于版本：20260811_12
创建时间：2026-08-11
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260811_13"
down_revision: str | Sequence[str] | None = "20260811_12"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """创建当前画像三表，并为已有 Product 幂等补建 DIRTY 任务。"""
    op.create_table(
        "product_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("source_fingerprint", sa.CHAR(length=64), nullable=True),
        sa.Column("comprehensive_text", sa.Text(), nullable=True),
        sa.Column("extractor_model", sa.String(length=128), nullable=True),
        sa.Column("rerank_model", sa.String(length=128), nullable=True),
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_stage", sa.String(length=16), nullable=True),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("embedded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('DIRTY', 'VECTOR_DIRTY', 'READY', 'FAILED')",
            name="ck_product_profiles_status",
        ),
        sa.CheckConstraint(
            "generation >= 1", name="ck_product_profiles_generation_positive"
        ),
        sa.CheckConstraint(
            "source_fingerprint IS NULL OR source_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_product_profiles_source_fingerprint_sha256",
        ),
        sa.CheckConstraint(
            "(lease_owner IS NULL) = (lease_until IS NULL)",
            name="ck_product_profiles_lease_pair",
        ),
        sa.CheckConstraint(
            "lease_owner IS NULL OR status IN ('DIRTY', 'VECTOR_DIRTY')",
            name="ck_product_profiles_lease_workable",
        ),
        sa.CheckConstraint(
            "failure_stage IS NULL OR failure_stage IN "
            "('RETRIEVAL', 'RERANK', 'EXTRACTION', 'EMBEDDING', 'INDEX')",
            name="ck_product_profiles_failure_stage",
        ),
        sa.CheckConstraint(
            "(status = 'DIRTY' AND source_fingerprint IS NULL "
            "AND comprehensive_text IS NULL AND failure_stage IS NULL "
            "AND error_code IS NULL AND embedded_at IS NULL) OR "
            "(status = 'VECTOR_DIRTY' AND source_fingerprint IS NOT NULL "
            "AND btrim(comprehensive_text) <> '' AND failure_stage IS NULL "
            "AND error_code IS NULL AND embedded_at IS NULL) OR "
            "(status = 'READY' AND source_fingerprint IS NOT NULL "
            "AND btrim(comprehensive_text) <> '' AND failure_stage IS NULL "
            "AND error_code IS NULL AND embedded_at IS NOT NULL) OR "
            "(status = 'FAILED' AND failure_stage IS NOT NULL "
            "AND error_code IS NOT NULL AND embedded_at IS NULL)",
            name="ck_product_profiles_state_fields",
        ),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("product_id", name="uq_product_profiles_product"),
    )
    op.create_index(
        "ix_product_profiles_profile_claim",
        "product_profiles",
        ["status", "lease_until", "updated_at"],
    )

    op.create_table(
        "product_profile_features",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("aspect", sa.String(length=24), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("has_content", sa.Boolean(), nullable=False),
        sa.Column(
            "evidence_document_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "retrieval_evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "aspect IN ('功能', '用途', '适用场景', '适用对象', '核心技术')",
            name="ck_product_profile_features_aspect",
        ),
        sa.CheckConstraint(
            "btrim(content) <> ''",
            name="ck_product_profile_features_content_non_blank",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(evidence_document_ids) = 'array'",
            name="ck_product_profile_features_evidence_ids_array",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(retrieval_evidence) = 'array'",
            name="ck_product_profile_features_retrieval_array",
        ),
        sa.CheckConstraint(
            "(has_content AND content <> '文档未明确说明' "
            "AND jsonb_array_length(evidence_document_ids) > 0) OR "
            "(NOT has_content AND content = '文档未明确说明' "
            "AND jsonb_array_length(evidence_document_ids) = 0)",
            name="ck_product_profile_features_content_evidence",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"], ["product_profiles.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "profile_id",
            "aspect",
            name="uq_product_profile_features_profile_aspect",
        ),
    )
    op.create_index(
        "ix_product_profile_features_aspect",
        "product_profile_features",
        ["aspect"],
    )

    op.create_table(
        "product_profile_embeddings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("vector_type", sa.String(length=24), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("source_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("dimension", sa.SmallInteger(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "vector_type IN ('功能', '用途', '适用场景', '适用对象', '核心技术', '综合画像')",
            name="ck_product_profile_embeddings_vector_type",
        ),
        sa.CheckConstraint(
            "btrim(source_text) <> ''",
            name="ck_product_profile_embeddings_source_non_blank",
        ),
        sa.CheckConstraint(
            "source_hash ~ '^[0-9a-f]{64}$'",
            name="ck_product_profile_embeddings_hash_sha256",
        ),
        sa.CheckConstraint(
            "model_name = 'text-embedding-v4'",
            name="ck_product_profile_embeddings_model",
        ),
        sa.CheckConstraint(
            "dimension = 1024",
            name="ck_product_profile_embeddings_dimension",
        ),
        sa.CheckConstraint(
            "generation >= 1",
            name="ck_product_profile_embeddings_generation_positive",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"], ["product_profiles.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "profile_id",
            "vector_type",
            name="uq_product_profile_embeddings_profile_vector",
        ),
    )
    op.create_index(
        "ix_product_profile_embeddings_vector_type",
        "product_profile_embeddings",
        ["vector_type"],
    )

    # 使用 product_id 作为一对一画像初始主键，无需依赖数据库 UUID 扩展。
    op.execute(
        sa.text(
            """
            INSERT INTO product_profiles (
                id, product_id, status, generation, created_at, updated_at
            )
            SELECT id, id, 'DIRTY', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
            FROM products
            ON CONFLICT (product_id) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    """只移除 PostgreSQL 画像表，不操作任何 Elasticsearch 索引。"""
    op.drop_index(
        "ix_product_profile_embeddings_vector_type",
        table_name="product_profile_embeddings",
    )
    op.drop_table("product_profile_embeddings")
    op.drop_index(
        "ix_product_profile_features_aspect",
        table_name="product_profile_features",
    )
    op.drop_table("product_profile_features")
    op.drop_index(
        "ix_product_profiles_profile_claim", table_name="product_profiles"
    )
    op.drop_table("product_profiles")
