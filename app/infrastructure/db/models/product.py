from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.category_profile import (
    CATEGORY_EMBEDDING_DIMENSION,
    CATEGORY_EMBEDDING_MODEL,
)
from app.domain.product import (
    PRODUCT_EMBEDDING_MODEL_MAX_LENGTH,
    PRODUCT_ERROR_CODE_MAX_LENGTH,
    PRODUCT_ES_DOCUMENT_ID_MAX_LENGTH,
    PRODUCT_MODEL_MAX_LENGTH,
    PRODUCT_NAME_MAX_LENGTH,
    PRODUCT_SPEC_NAME_MAX_LENGTH,
    ProductEmbeddingStatus,
    ProductFactStatus,
    ProductStatus,
)
from app.infrastructure.db.base import Base
from app.shared.constants import (
    EMBEDDING_LEASE_OWNER_MAX_LENGTH,
    INITIAL_EMBEDDING_GENERATION,
    OBJECT_KEY_MAX_LENGTH,
    SHA256_HEX_DIGEST_LENGTH,
)


PRODUCT_STATUS_MAX_LENGTH = 16
PRODUCT_EMBEDDING_STATUS_MAX_LENGTH = 16
PRODUCT_FACT_STATUS_MAX_LENGTH = 16


def _sql_values(values: list[str]) -> str:
    """从内部枚举生成数据库 CHECK 常量，避免模型约束与领域枚举漂移。"""
    return ", ".join(f"'{value}'" for value in values)


PRODUCT_STATUS_SQL_VALUES = _sql_values([item.value for item in ProductStatus])
PRODUCT_EMBEDDING_STATUS_SQL_VALUES = _sql_values(
    [item.value for item in ProductEmbeddingStatus]
)
PRODUCT_FACT_STATUS_SQL_VALUES = _sql_values(
    [item.value for item in ProductFactStatus]
)
SHA256_SQL_PATTERN = f"^[0-9a-f]{{{SHA256_HEX_DIGEST_LENGTH}}}$"


class ProductModel(Base):
    """由一个不可变原始文档版本识别出的具体产品或无型号单产品。"""

    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint(
            "(category_id IS NULL AND category_level IS NULL) OR "
            "(category_id IS NOT NULL AND category_level IS NOT NULL)",
            name="ck_products_category_assignment_pair",
        ),
        CheckConstraint(
            "btrim(name) <> ''",
            name="ck_products_name_non_blank",
        ),
        CheckConstraint(
            "model IS NULL OR btrim(model) <> ''",
            name="ck_products_model_null_or_non_blank",
        ),
        CheckConstraint(
            "btrim(source_object_key) <> ''",
            name="ck_products_source_object_key_non_blank",
        ),
        CheckConstraint(
            f"source_hash ~ '{SHA256_SQL_PATTERN}'",
            name="ck_products_source_hash_sha256",
        ),
        CheckConstraint(
            f"status IN ({PRODUCT_STATUS_SQL_VALUES})",
            name="ck_products_status",
        ),
        CheckConstraint(
            f"embedding_status IN ({PRODUCT_EMBEDDING_STATUS_SQL_VALUES})",
            name="ck_products_embedding_status",
        ),
        ForeignKeyConstraint(
            ["category_id", "category_level"],
            ["product_categories.id", "product_categories.category_level"],
            ondelete="RESTRICT",
            name="fk_products_category_assignment",
        ),
        Index("ix_products_category_status", "category_id", "status"),
        Index("ix_products_document", "document_id"),
        Index(
            "uq_products_document_name_without_model",
            "document_id",
            "name",
            unique=True,
            postgresql_where=text("model IS NULL"),
        ),
        Index(
            "uq_products_document_name_model",
            "document_id",
            "name",
            "model",
            unique=True,
            postgresql_where=text("model IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    category_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    category_level: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    document_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("ori_documents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(PRODUCT_NAME_MAX_LENGTH), nullable=False)
    model: Mapped[str | None] = mapped_column(
        String(PRODUCT_MODEL_MAX_LENGTH), nullable=True
    )
    source_object_key: Mapped[str] = mapped_column(
        String(OBJECT_KEY_MAX_LENGTH), nullable=False
    )
    source_hash: Mapped[str] = mapped_column(
        CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=False
    )
    status: Mapped[str] = mapped_column(String(PRODUCT_STATUS_MAX_LENGTH), nullable=False)
    embedding_status: Mapped[str] = mapped_column(
        String(PRODUCT_EMBEDDING_STATUS_MAX_LENGTH), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductSemanticTextModel(Base):
    """产品的统一语义块及其 Elasticsearch 向量生成元数据。"""

    __tablename__ = "product_semantic_texts"
    __table_args__ = (
        CheckConstraint(
            "btrim(semantic_text) <> ''",
            name="ck_product_semantic_texts_non_blank",
        ),
        CheckConstraint(
            f"source_hash ~ '{SHA256_SQL_PATTERN}'",
            name="ck_product_semantic_texts_source_hash_sha256",
        ),
        CheckConstraint(
            "CASE WHEN jsonb_typeof(source_refs) = 'array' "
            "THEN jsonb_array_length(source_refs) > 0 ELSE FALSE END",
            name="ck_product_semantic_texts_source_refs_non_empty_array",
        ),
        CheckConstraint(
            "sequence_no >= 1",
            name="ck_product_semantic_texts_sequence_positive",
        ),
        CheckConstraint(
            f"embedding_model = '{CATEGORY_EMBEDDING_MODEL}'",
            name="ck_product_semantic_texts_embedding_model",
        ),
        CheckConstraint(
            f"embedding_dimension = {CATEGORY_EMBEDDING_DIMENSION}",
            name="ck_product_semantic_texts_embedding_dimension",
        ),
        CheckConstraint(
            f"embedding_status IN ({PRODUCT_EMBEDDING_STATUS_SQL_VALUES})",
            name="ck_product_semantic_texts_embedding_status",
        ),
        CheckConstraint(
            "embedding_generation >= 1",
            name="ck_product_semantic_texts_embedding_generation_positive",
        ),
        CheckConstraint(
            "(embedding_lease_owner IS NULL) = (embedding_lease_until IS NULL)",
            name="ck_product_semantic_texts_embedding_lease_pair",
        ),
        CheckConstraint(
            "embedding_lease_owner IS NULL OR "
            "(embedding_status = 'NOT_DONE' AND error_code IS NULL)",
            name="ck_product_semantic_texts_embedding_lease_dirty",
        ),
        CheckConstraint(
            "(embedding_status = 'NOT_DONE' AND error_code IS NULL AND embedded_at IS NULL) "
            "OR (embedding_status = 'DONE' AND error_code IS NULL "
            "AND embedded_at IS NOT NULL) "
            "OR (embedding_status = 'NOT_DONE' AND error_code IS NOT NULL "
            "AND embedded_at IS NULL)",
            name="ck_product_semantic_texts_embedding_state_fields",
        ),
        UniqueConstraint(
            "product_id",
            "sequence_no",
            name="uq_product_semantic_texts_product_document_sequence",
        ),
        UniqueConstraint(
            "es_document_id",
            name="uq_product_semantic_texts_es_document",
        ),
        Index(
            "ix_product_semantic_texts_product_status",
            "product_id",
            "embedding_status",
        ),
        Index(
            "ix_product_semantic_texts_embedding_status",
            "embedding_status",
        ),
        Index(
            "ix_product_semantic_texts_embedding_claim",
            "embedding_status",
            "embedding_lease_until",
            "updated_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
    )
    semantic_text: Mapped[str] = mapped_column(Text, nullable=False)
    source_hash: Mapped[str] = mapped_column(
        CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=False
    )
    source_refs: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    # 该序号是产品最终语义块的一基连续顺序，合并和拆分完成后重新编号。
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding_model: Mapped[str] = mapped_column(
        String(PRODUCT_EMBEDDING_MODEL_MAX_LENGTH), nullable=False
    )
    embedding_dimension: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    es_document_id: Mapped[str] = mapped_column(
        String(PRODUCT_ES_DOCUMENT_ID_MAX_LENGTH), nullable=False
    )
    embedding_status: Mapped[str] = mapped_column(
        String(PRODUCT_EMBEDDING_STATUS_MAX_LENGTH), nullable=False
    )
    embedding_generation: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=INITIAL_EMBEDDING_GENERATION,
    )
    embedding_lease_owner: Mapped[str | None] = mapped_column(
        String(EMBEDDING_LEASE_OWNER_MAX_LENGTH), nullable=True
    )
    embedding_lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(
        String(PRODUCT_ERROR_CODE_MAX_LENGTH), nullable=True
    )
    embedded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductSpecificationModel(Base):
    """产品的单个 KV 参数；同名冲突值以多行形式保留完整证据。"""

    __tablename__ = "product_specifications"
    __table_args__ = (
        CheckConstraint(
            "btrim(spec_name) <> ''",
            name="ck_product_specifications_name_non_blank",
        ),
        CheckConstraint(
            "value_text IS NOT NULL OR value_json IS NOT NULL",
            name="ck_product_specifications_value_present",
        ),
        CheckConstraint(
            f"fact_status IN ({PRODUCT_FACT_STATUS_SQL_VALUES})",
            name="ck_product_specifications_fact_status",
        ),
        CheckConstraint(
            "CASE WHEN jsonb_typeof(source_refs) = 'array' "
            "THEN jsonb_array_length(source_refs) > 0 ELSE FALSE END",
            name="ck_product_specifications_source_refs_non_empty_array",
        ),
        Index(
            "ix_product_specifications_product_name",
            "product_id",
            "spec_name",
        ),
        Index(
            "ix_product_specifications_product_status",
            "product_id",
            "fact_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
    )
    spec_name: Mapped[str] = mapped_column(
        String(PRODUCT_SPEC_NAME_MAX_LENGTH), nullable=False
    )
    value_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    value_json: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    fact_status: Mapped[str] = mapped_column(
        String(PRODUCT_FACT_STATUS_MAX_LENGTH), nullable=False
    )
    source_refs: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
