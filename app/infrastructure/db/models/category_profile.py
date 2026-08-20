from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.category_profile import (
    CATEGORY_EMBEDDING_DIMENSION,
    CATEGORY_EMBEDDING_ERROR_CODE_MAX_LENGTH,
    CATEGORY_EMBEDDING_MODEL,
    BoundaryStatus,
    CategoryEmbeddingStatus,
    CategoryStatus,
    CategoryVectorType,
)
from app.infrastructure.db.base import Base
from app.shared.constants import (
    EMBEDDING_LEASE_OWNER_MAX_LENGTH,
    INITIAL_EMBEDDING_GENERATION,
    SHA256_HEX_DIGEST_LENGTH,
)


CATEGORY_NAME_MAX_LENGTH = 255
CATEGORY_STATUS_MAX_LENGTH = 16
CATEGORY_SEMANTIC_ASPECT_MAX_LENGTH = 32
CATEGORY_EMBEDDING_MODEL_MAX_LENGTH = 128


def _sql_values(values: list[str]) -> str:
    """仅由内部枚举生成数据库 CHECK 常量，避免手写值与领域契约漂移。"""
    return ", ".join(f"'{value}'" for value in values)


CATEGORY_STATUS_SQL_VALUES = _sql_values([item.value for item in CategoryStatus])
CATEGORY_EMBEDDING_STATUS_SQL_VALUES = _sql_values(
    [item.value for item in CategoryEmbeddingStatus]
)
BOUNDARY_STATUS_SQL_VALUES = _sql_values([item.value for item in BoundaryStatus])
CATEGORY_VECTOR_TYPE_SQL_VALUES = _sql_values(
    [item.value for item in CategoryVectorType]
)


class ProductCategoryModel(Base):
    """人工预置的类别当前数据；同一名称只保留一份最新内容。"""

    __tablename__ = "product_categories"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({CATEGORY_STATUS_SQL_VALUES})",
            name="ck_product_categories_status",
        ),
        CheckConstraint(
            f"embedding_status IN ({CATEGORY_EMBEDDING_STATUS_SQL_VALUES})",
            name="ck_product_categories_embedding_status",
        ),
        CheckConstraint(
            "embedding_generation >= 1",
            name="ck_product_categories_embedding_generation_positive",
        ),
        CheckConstraint(
            "(embedding_lease_owner IS NULL) = (embedding_lease_until IS NULL)",
            name="ck_product_categories_embedding_lease_pair",
        ),
        CheckConstraint(
            "embedding_lease_owner IS NULL OR "
            "(embedding_status = 'NOT_DONE' AND embedding_error_code IS NULL)",
            name="ck_product_categories_embedding_lease_dirty",
        ),
        CheckConstraint(
            "category_level >= 1",
            name="ck_product_categories_level_positive",
        ),
        CheckConstraint(
            "parent_id IS NULL OR parent_id <> id",
            name="ck_product_categories_parent_not_self",
        ),
        CheckConstraint(
            "status <> 'DONE' OR btrim(definition) <> ''",
            name="ck_product_categories_active_definition",
        ),
        CheckConstraint(
            "(embedding_status = 'DONE' AND embedding_error_code IS NULL) OR "
            "embedding_status = 'NOT_DONE'",
            name="ck_product_categories_embedding_error_state",
        ),
        # 产品使用 (category_id, category_level) 组合外键，将 level=2 要求下沉到数据库。
        UniqueConstraint(
            "id",
            "category_level",
            name="uq_product_categories_id_level",
        ),
        UniqueConstraint("name", name="uq_product_categories_name"),
        Index("ix_product_categories_parent", "parent_id"),
        Index("ix_product_categories_status_level", "status", "category_level"),
        Index(
            "ix_product_categories_embedding_claim",
            "embedding_status",
            "embedding_lease_until",
            "updated_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(CATEGORY_NAME_MAX_LENGTH), nullable=False)
    parent_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey("product_categories.id", ondelete="RESTRICT"),
        nullable=True,
    )
    category_level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    definition: Mapped[str] = mapped_column(Text, nullable=False)
    keywords: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    search_boost_terms: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    status: Mapped[str] = mapped_column(
        String(CATEGORY_STATUS_MAX_LENGTH), nullable=False
    )
    embedding_status: Mapped[str] = mapped_column(
        String(CATEGORY_STATUS_MAX_LENGTH), nullable=False
    )
    embedding_error_code: Mapped[str | None] = mapped_column(
        String(CATEGORY_EMBEDDING_ERROR_CODE_MAX_LENGTH), nullable=True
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
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductCategoryFeatureModel(Base):
    """类别六类当前内容及其 Elasticsearch 向量生成元数据。"""

    __tablename__ = "product_category_features"
    __table_args__ = (
        CheckConstraint(
            f"aspect IN ({CATEGORY_VECTOR_TYPE_SQL_VALUES})",
            name="ck_product_category_features_type",
        ),
        CheckConstraint(
            "btrim(content) <> ''",
            name="ck_product_category_features_content_non_blank",
        ),
        CheckConstraint(
            "(embedding_source_hash IS NULL "
            "AND embedding_model_name IS NULL "
            "AND embedding_dimension IS NULL) OR "
            "(embedding_source_hash IS NOT NULL "
            "AND embedding_model_name IS NOT NULL "
            "AND embedding_dimension IS NOT NULL)",
            name="ck_product_category_features_embedding_metadata_all_or_none",
        ),
        CheckConstraint(
            "embedding_source_hash IS NULL OR "
            f"char_length(embedding_source_hash) = {SHA256_HEX_DIGEST_LENGTH}",
            name="ck_product_category_features_embedding_hash_length",
        ),
        CheckConstraint(
            "embedding_model_name IS NULL OR "
            f"embedding_model_name = '{CATEGORY_EMBEDDING_MODEL}'",
            name="ck_product_category_features_embedding_model",
        ),
        CheckConstraint(
            "embedding_dimension IS NULL OR "
            f"embedding_dimension = {CATEGORY_EMBEDDING_DIMENSION}",
            name="ck_product_category_features_embedding_dimension",
        ),
        UniqueConstraint(
            "category_id",
            "aspect",
            name="uq_product_category_features_category_aspect",
        ),
        Index(
            "ix_product_category_features_category_aspect",
            "category_id",
            "aspect",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    category_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_categories.id", ondelete="CASCADE"),
        nullable=False,
    )
    aspect: Mapped[str] = mapped_column(
        String(CATEGORY_SEMANTIC_ASPECT_MAX_LENGTH), nullable=False
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_source_hash: Mapped[str | None] = mapped_column(
        CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=True
    )
    embedding_model_name: Mapped[str | None] = mapped_column(
        String(CATEGORY_EMBEDDING_MODEL_MAX_LENGTH), nullable=True
    )
    embedding_dimension: Mapped[int | None] = mapped_column(
        SmallInteger, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductCategoryBoundaryModel(Base):
    """一行保存一对规范化类别的最新边界及双方各自特征。"""

    __tablename__ = "product_category_boundaries"
    __table_args__ = (
        CheckConstraint(
            "category_a_id < category_b_id",
            name="ck_product_category_boundaries_canonical_pair",
        ),
        CheckConstraint(
            f"status IN ({BOUNDARY_STATUS_SQL_VALUES})",
            name="ck_product_category_boundaries_status",
        ),
        UniqueConstraint(
            "category_a_id",
            "category_b_id",
            name="uq_product_category_boundaries_pair",
        ),
        Index("ix_product_category_boundaries_category_a", "category_a_id"),
        Index("ix_product_category_boundaries_category_b", "category_b_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    category_a_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    category_b_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    category_a_features: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    category_b_features: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    status: Mapped[str] = mapped_column(
        String(CATEGORY_STATUS_MAX_LENGTH), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
