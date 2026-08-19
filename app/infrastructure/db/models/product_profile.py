from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.product_profile import (
    PRODUCT_PROFILE_UNKNOWN_CONTENT,
    ProductProfileAspect,
    ProductProfileFailureStage,
    ProductProfileStatus,
    ProductProfileVectorType,
)
from app.infrastructure.db.base import Base
from app.shared.constants import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    EMBEDDING_LEASE_OWNER_MAX_LENGTH,
    INITIAL_EMBEDDING_GENERATION,
    SHA256_HEX_DIGEST_LENGTH,
)


PRODUCT_PROFILE_STATUS_MAX_LENGTH = 16
PRODUCT_PROFILE_TYPE_MAX_LENGTH = 24
PRODUCT_PROFILE_FAILURE_STAGE_MAX_LENGTH = 16
PRODUCT_PROFILE_ERROR_CODE_MAX_LENGTH = 128
PRODUCT_PROFILE_MODEL_MAX_LENGTH = 128
PRODUCT_PROFILE_PROMPT_VERSION_MAX_LENGTH = 32


def _sql_values(values: list[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


PROFILE_STATUS_SQL_VALUES = _sql_values([item.value for item in ProductProfileStatus])
PROFILE_ASPECT_SQL_VALUES = _sql_values([item.value for item in ProductProfileAspect])
PROFILE_VECTOR_SQL_VALUES = _sql_values([item.value for item in ProductProfileVectorType])
PROFILE_FAILURE_STAGE_SQL_VALUES = _sql_values(
    [item.value for item in ProductProfileFailureStage]
)
SHA256_SQL_PATTERN = f"^[0-9a-f]{{{SHA256_HEX_DIGEST_LENGTH}}}$"


class ProductProfileModel(Base):
    """每个 Product 的当前画像生成状态和综合画像，不保存历史版本。"""

    __tablename__ = "product_profiles"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({PROFILE_STATUS_SQL_VALUES})",
            name="ck_product_profiles_status",
        ),
        CheckConstraint(
            "generation >= 1",
            name="ck_product_profiles_generation_positive",
        ),
        CheckConstraint(
            "source_fingerprint IS NULL OR "
            f"source_fingerprint ~ '{SHA256_SQL_PATTERN}'",
            name="ck_product_profiles_source_fingerprint_sha256",
        ),
        CheckConstraint(
            "(lease_owner IS NULL) = (lease_until IS NULL)",
            name="ck_product_profiles_lease_pair",
        ),
        CheckConstraint(
            "lease_owner IS NULL OR status IN ('DIRTY', 'VECTOR_DIRTY')",
            name="ck_product_profiles_lease_workable",
        ),
        CheckConstraint(
            f"failure_stage IS NULL OR failure_stage IN ({PROFILE_FAILURE_STAGE_SQL_VALUES})",
            name="ck_product_profiles_failure_stage",
        ),
        CheckConstraint(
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
        UniqueConstraint("product_id", name="uq_product_profiles_product"),
        Index(
            "ix_product_profiles_profile_claim",
            "status",
            "lease_until",
            "updated_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    product_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(PRODUCT_PROFILE_STATUS_MAX_LENGTH), nullable=False
    )
    generation: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=INITIAL_EMBEDDING_GENERATION
    )
    source_fingerprint: Mapped[str | None] = mapped_column(
        CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=True
    )
    comprehensive_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    extractor_model: Mapped[str | None] = mapped_column(
        String(PRODUCT_PROFILE_MODEL_MAX_LENGTH), nullable=True
    )
    rerank_model: Mapped[str | None] = mapped_column(
        String(PRODUCT_PROFILE_MODEL_MAX_LENGTH), nullable=True
    )
    prompt_version: Mapped[str | None] = mapped_column(
        String(PRODUCT_PROFILE_PROMPT_VERSION_MAX_LENGTH), nullable=True
    )
    lease_owner: Mapped[str | None] = mapped_column(
        String(EMBEDDING_LEASE_OWNER_MAX_LENGTH), nullable=True
    )
    lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    failure_stage: Mapped[str | None] = mapped_column(
        String(PRODUCT_PROFILE_FAILURE_STAGE_MAX_LENGTH), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(
        String(PRODUCT_PROFILE_ERROR_CODE_MAX_LENGTH), nullable=True
    )
    embedded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductProfileFeatureModel(Base):
    """五类当前画像内容及最终证据链。"""

    __tablename__ = "product_profile_features"
    __table_args__ = (
        CheckConstraint(
            f"aspect IN ({PROFILE_ASPECT_SQL_VALUES})",
            name="ck_product_profile_features_aspect",
        ),
        CheckConstraint(
            "btrim(content) <> ''",
            name="ck_product_profile_features_content_non_blank",
        ),
        CheckConstraint(
            "jsonb_typeof(evidence_document_ids) = 'array'",
            name="ck_product_profile_features_evidence_ids_array",
        ),
        CheckConstraint(
            "jsonb_typeof(retrieval_evidence) = 'array'",
            name="ck_product_profile_features_retrieval_array",
        ),
        CheckConstraint(
            "(has_content AND content <> '"
            + PRODUCT_PROFILE_UNKNOWN_CONTENT
            + "' AND jsonb_array_length(evidence_document_ids) > 0) OR "
            "(NOT has_content AND content = '"
            + PRODUCT_PROFILE_UNKNOWN_CONTENT
            + "' AND jsonb_array_length(evidence_document_ids) = 0)",
            name="ck_product_profile_features_content_evidence",
        ),
        UniqueConstraint(
            "profile_id",
            "aspect",
            name="uq_product_profile_features_profile_aspect",
        ),
        Index("ix_product_profile_features_aspect", "aspect"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    profile_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    aspect: Mapped[str] = mapped_column(
        String(PRODUCT_PROFILE_TYPE_MAX_LENGTH), nullable=False
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    has_content: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence_document_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    retrieval_evidence: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProductProfileEmbeddingModel(Base):
    """画像向量当前元数据；稠密向量值只写 Elasticsearch。"""

    __tablename__ = "product_profile_embeddings"
    __table_args__ = (
        CheckConstraint(
            f"vector_type IN ({PROFILE_VECTOR_SQL_VALUES})",
            name="ck_product_profile_embeddings_vector_type",
        ),
        CheckConstraint(
            "btrim(source_text) <> ''",
            name="ck_product_profile_embeddings_source_non_blank",
        ),
        CheckConstraint(
            f"source_hash ~ '{SHA256_SQL_PATTERN}'",
            name="ck_product_profile_embeddings_hash_sha256",
        ),
        CheckConstraint(
            f"model_name = '{DEFAULT_EMBEDDING_MODEL}'",
            name="ck_product_profile_embeddings_model",
        ),
        CheckConstraint(
            f"dimension = {DEFAULT_EMBEDDING_DIMENSION}",
            name="ck_product_profile_embeddings_dimension",
        ),
        CheckConstraint(
            "generation >= 1",
            name="ck_product_profile_embeddings_generation_positive",
        ),
        UniqueConstraint(
            "profile_id",
            "vector_type",
            name="uq_product_profile_embeddings_profile_vector",
        ),
        Index("ix_product_profile_embeddings_vector_type", "vector_type"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    profile_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("product_profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    vector_type: Mapped[str] = mapped_column(
        String(PRODUCT_PROFILE_TYPE_MAX_LENGTH), nullable=False
    )
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    source_hash: Mapped[str] = mapped_column(
        CHAR(SHA256_HEX_DIGEST_LENGTH), nullable=False
    )
    model_name: Mapped[str] = mapped_column(
        String(PRODUCT_PROFILE_MODEL_MAX_LENGTH), nullable=False
    )
    dimension: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
