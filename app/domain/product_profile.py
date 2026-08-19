from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from app.domain.product import Product, ProductSemanticText, normalize_product_text
from app.shared.constants import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    INITIAL_EMBEDDING_GENERATION,
)


PRODUCT_PROFILE_UNKNOWN_CONTENT = "文档未明确说明"
PRODUCT_PROFILE_ES_DOCUMENT_PREFIX = "product-profile"
PRODUCT_PROFILE_PROMPT_VERSION = "1.0"


class ProductProfileAspect(StrEnum):
    """需要从 Product 原文证据中独立提取的五个业务方面。"""

    功能 = "功能"
    用途 = "用途"
    适用场景 = "适用场景"
    适用对象 = "适用对象"
    核心技术 = "核心技术"


class ProductProfileVectorType(StrEnum):
    """一个 Product 固定生成的六类画像向量。"""

    功能 = "功能"
    用途 = "用途"
    适用场景 = "适用场景"
    适用对象 = "适用对象"
    核心技术 = "核心技术"
    综合画像 = "综合画像"


class ProductProfileStatus(StrEnum):
    """画像内容生成及画像向量同步的当前状态。"""

    DIRTY = "DIRTY"
    VECTOR_DIRTY = "VECTOR_DIRTY"
    READY = "READY"
    FAILED = "FAILED"


class ProductProfileFailureStage(StrEnum):
    """永久失败发生的受限阶段，不保存远程响应或原始敏感正文。"""

    RETRIEVAL = "RETRIEVAL"
    RERANK = "RERANK"
    EXTRACTION = "EXTRACTION"
    EMBEDDING = "EMBEDDING"
    INDEX = "INDEX"


class ProductProfileRetrievalEvidence(BaseModel):
    """一条进入 LLM 证据白名单的原文语义块及其三段召回分数。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str = Field(min_length=1)
    sequence_no: int = Field(ge=1)
    source_hash: str = Field(min_length=64, max_length=64)
    bm25_score: float | None = Field(default=None, gt=0)
    vector_similarity: float | None = Field(default=None, ge=-1, le=1)
    rerank_score: float = Field(ge=0, le=1)


class ProductSemanticCandidate(BaseModel):
    """从原 Product 全文索引召回并通过当前 PG 快照校验的候选块。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str = Field(min_length=1)
    sequence_no: int = Field(ge=1)
    semantic_text: str = Field(min_length=1)
    source_hash: str = Field(min_length=64, max_length=64)
    generation: int = Field(ge=1)
    bm25_score: float | None = Field(default=None, gt=0)
    vector_similarity: float | None = Field(default=None, ge=-1, le=1)

    @model_validator(mode="after")
    def require_a_retrieval_channel(self) -> Self:
        if self.bm25_score is None and self.vector_similarity is None:
            raise ValueError("semantic candidate requires a retrieval score")
        return self


class RerankResult(BaseModel):
    """兼容 Rerank 服务返回的文档下标和归一化相关分。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    index: int = Field(ge=0)
    score: float = Field(ge=0, le=1)


class ProductProfileFeatureData(BaseModel):
    """一个画像方面的当前内容及被 LLM 实际引用的证据 ID。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    aspect: ProductProfileAspect
    content: str = Field(min_length=1)
    has_content: bool
    evidence_document_ids: tuple[str, ...] = ()
    retrieval_evidence: tuple[ProductProfileRetrievalEvidence, ...] = ()

    @field_validator("content")
    @classmethod
    def normalize_content(cls, value: str) -> str:
        normalized = normalize_product_text(value)
        if not normalized:
            raise ValueError("product profile content must not be blank")
        return normalized

    @field_validator("evidence_document_ids")
    @classmethod
    def require_distinct_evidence_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(value.strip() for value in values)
        if any(not value for value in normalized):
            raise ValueError("profile evidence document id must not be blank")
        if len(set(normalized)) != len(normalized):
            raise ValueError("profile evidence document ids must be distinct")
        return normalized

    @model_validator(mode="after")
    def validate_content_evidence_contract(self) -> Self:
        if not self.has_content:
            if self.content != PRODUCT_PROFILE_UNKNOWN_CONTENT or self.evidence_document_ids:
                raise ValueError(
                    "unknown profile feature must use fixed content without evidence"
                )
        elif (
            self.content == PRODUCT_PROFILE_UNKNOWN_CONTENT
            or not self.evidence_document_ids
        ):
            raise ValueError("content profile feature requires non-unknown evidence")

        retrieved_ids = {item.document_id for item in self.retrieval_evidence}
        if retrieved_ids and not set(self.evidence_document_ids).issubset(retrieved_ids):
            raise ValueError("profile evidence must belong to reranked retrieval results")
        return self


class ProductProfileFeature(ProductProfileFeatureData):
    """PostgreSQL 中持久化的一个 Product 画像方面。"""

    id: UUID
    profile_id: UUID
    created_at: datetime
    updated_at: datetime


class ProductProfileEmbeddingMetadata(BaseModel):
    """画像 ES 向量的可审计元数据；向量值只保存在 Elasticsearch。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    vector_type: ProductProfileVectorType
    source_text: str = Field(min_length=1)
    generation: int = Field(ge=INITIAL_EMBEDDING_GENERATION)
    model_name: str = DEFAULT_EMBEDDING_MODEL
    dimension: int = DEFAULT_EMBEDDING_DIMENSION

    @field_validator("source_text")
    @classmethod
    def require_source_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("profile embedding source text must not be blank")
        return normalized

    @model_validator(mode="after")
    def validate_embedding_contract(self) -> Self:
        if self.model_name != DEFAULT_EMBEDDING_MODEL:
            raise ValueError("unsupported product profile embedding model")
        if self.dimension != DEFAULT_EMBEDDING_DIMENSION:
            raise ValueError("product profile embedding dimension must be 1024")
        return self

    @computed_field
    @property
    def source_hash(self) -> str:
        return hashlib.sha256(self.source_text.encode("utf-8")).hexdigest()


class ProductProfile(BaseModel):
    """产品画像当前快照；只保存当前内容，不维护历史画像版本。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    product: Product
    status: ProductProfileStatus
    generation: int = Field(ge=INITIAL_EMBEDDING_GENERATION)
    source_fingerprint: str | None = None
    comprehensive_text: str | None = None
    features: tuple[ProductProfileFeature, ...] = ()
    extractor_model: str | None = None
    rerank_model: str | None = None
    prompt_version: str | None = None
    failure_stage: ProductProfileFailureStage | None = None
    error_code: str | None = None
    embedded_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ProductProfileWorkItem(BaseModel):
    """持有画像租约的当前 Product、全文向量快照和画像状态。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    profile: ProductProfile
    semantic_texts: tuple[ProductSemanticText, ...]
    source_fingerprint: str

    @model_validator(mode="after")
    def validate_work_snapshot(self) -> Self:
        if any(
            semantic.product_id != self.profile.product.id
            for semantic in self.semantic_texts
        ):
            raise ValueError("profile work item contains another product semantic text")
        expected = build_product_profile_source_fingerprint(self.semantic_texts)
        if expected != self.source_fingerprint:
            raise ValueError("profile work item source fingerprint is inconsistent")
        return self


def build_product_profile_es_document_id(
    product_id: UUID,
    vector_type: ProductProfileVectorType,
) -> str:
    """由 Product 和中文画像类型生成可幂等覆盖的 ES 文档 ID。"""
    return f"{PRODUCT_PROFILE_ES_DOCUMENT_PREFIX}:{product_id}:{vector_type.value}"


def build_product_profile_source_fingerprint(
    semantic_texts: tuple[ProductSemanticText, ...],
) -> str:
    """摘要当前全文向量快照，阻止过期召回或 LLM 结果写回。"""
    if not semantic_texts:
        raise ValueError("product profile source semantics must not be empty")
    ordered = tuple(sorted(semantic_texts, key=lambda item: item.sequence_no))
    expected_sequences = tuple(range(1, len(ordered) + 1))
    if tuple(item.sequence_no for item in ordered) != expected_sequences:
        raise ValueError("product profile source sequences must be contiguous")
    payload = [
        {
            "document_id": item.es_document_id,
            "source_hash": item.source_hash,
            "generation": item.embedding_generation,
        }
        for item in ordered
    ]
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_product_profile_sources(
    features: tuple[ProductProfileFeatureData | ProductProfileFeature, ...],
) -> dict[ProductProfileVectorType, str]:
    """按固定顺序构造五个单项文本及用户要求格式的综合画像文本。"""
    by_aspect: dict[ProductProfileAspect, ProductProfileFeatureData | ProductProfileFeature] = {}
    for feature in features:
        if feature.aspect in by_aspect:
            raise ValueError("product profile must contain complete five aspects")
        by_aspect[feature.aspect] = feature
    if set(by_aspect) != set(ProductProfileAspect):
        raise ValueError("product profile must contain complete five aspects")

    individual: dict[ProductProfileVectorType, str] = {}
    composite_sections: list[str] = []
    for aspect in ProductProfileAspect:
        content = by_aspect[aspect].content
        section = f"{aspect.value}：\n{content}"
        individual[ProductProfileVectorType(aspect.value)] = section
        composite_sections.append(section)
    composite = "{" + "\n\n".join(composite_sections) + "}"
    return {
        **individual,
        ProductProfileVectorType.综合画像: composite,
    }
