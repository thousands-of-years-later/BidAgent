from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.document_ir import (
    DocumentBlockSource,
    DocumentBlockType,
    DocumentPaginationKind,
)


MODEL_WHITESPACE_PATTERN = re.compile(r"\s+")
MODEL_SCOPE_SCHEMA_VERSION = "1.0"
MINIMUM_MULTIPLE_MODEL_COUNT = 2


def normalized_model_key(model: str) -> str:
    """生成仅用于型号校验和去重的稳定键，不修改对外展示值。"""
    normalized = unicodedata.normalize("NFKC", model)
    return MODEL_WHITESPACE_PATTERN.sub("", normalized).casefold()


def _validated_models(models: tuple[str, ...]) -> tuple[str, ...]:
    """拒绝空白或规范化后重复的具体型号。"""
    stripped = tuple(model.strip() for model in models)
    if any(not model for model in stripped):
        raise ValueError("models must contain concrete non-empty values")
    normalized = tuple(normalized_model_key(model) for model in stripped)
    if len(set(normalized)) != len(normalized):
        raise ValueError("models must be distinct after normalization")
    return stripped


class ProductModelScopeAnalysisStatus(StrEnum):
    """多型号文档逐块适用范围鉴别任务的持久化状态。"""

    QUEUED = "QUEUED"
    ANALYZING = "ANALYZING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ScopedBlockSourceReference(BaseModel):
    """派生块引用的单个原始块及其确定性源定位。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    block_id: str = Field(min_length=1)
    source: DocumentBlockSource


class ScopedDocumentBlock(BaseModel):
    """带具体型号适用范围且可追溯到原始块的派生内容块。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    type: DocumentBlockType
    text: str
    level: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    target_bookmark: str | None = None
    applicable_models: tuple[str, ...] = Field(min_length=1)
    source_blocks: tuple[ScopedBlockSourceReference, ...] = Field(min_length=1)
    source_block_ids: tuple[str, ...] | None = None

    @model_validator(mode="after")
    def validate_models_and_sources(self) -> "ScopedDocumentBlock":
        object.__setattr__(
            self,
            "applicable_models",
            _validated_models(self.applicable_models),
        )
        source_ids = tuple(reference.block_id for reference in self.source_blocks)
        if len(set(source_ids)) != len(source_ids):
            raise ValueError("source block references must be distinct")
        if self.source_block_ids is not None and self.source_block_ids != source_ids:
            raise ValueError("source block ids must match source references")
        # 未显式提供时（例如代码内构造），从来源引用派生；JSON 往返时
        # 显式保存的 ID 作为持久化证据链被校验而非丢弃。
        if self.source_block_ids is None:
            object.__setattr__(self, "source_block_ids", source_ids)
        return self


class ScopedDocumentPage(BaseModel):
    """保留原始分页/结构单元位置的派生页面。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_order: int = Field(ge=1)
    physical_page_number: int | None = Field(default=None, ge=1)
    printed_page_label: str | None = None
    blocks: tuple[ScopedDocumentBlock, ...]


class ScopedDocumentIR(BaseModel):
    """多型号适用范围鉴别后的不可变派生文档结构。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = MODEL_SCOPE_SCHEMA_VERSION
    source_document_ir_schema_version: str
    document_id: str = Field(min_length=1)
    parser_name: str
    parser_version: str
    parser_backend: str
    pagination_kind: DocumentPaginationKind
    models: tuple[str, ...] = Field(min_length=MINIMUM_MULTIPLE_MODEL_COUNT)
    pages: tuple[ScopedDocumentPage, ...]

    @model_validator(mode="after")
    def validate_document_models(self) -> "ScopedDocumentIR":
        validated_models = _validated_models(self.models)
        object.__setattr__(self, "models", validated_models)
        allowed = {normalized_model_key(model) for model in validated_models}
        for page in self.pages:
            for block in page.blocks:
                block_models = {
                    normalized_model_key(model) for model in block.applicable_models
                }
                if not block_models.issubset(allowed):
                    raise ValueError("block models must belong to document model whitelist")
        return self


class ProductModelScopeAnalysis(BaseModel):
    """独立逐块型号范围任务的查询快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    product_scope_analysis_id: UUID
    status: ProductModelScopeAnalysisStatus
    models: tuple[str, ...] = Field(min_length=MINIMUM_MULTIPLE_MODEL_COUNT)
    result_object_key: str | None = None
    error_code: str | None = None
    version: int = Field(ge=1)
    attempt_count: int = Field(ge=0)
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def validate_snapshot(self) -> "ProductModelScopeAnalysis":
        object.__setattr__(self, "models", _validated_models(self.models))
        if (
            self.status is ProductModelScopeAnalysisStatus.COMPLETED
            and self.result_object_key is None
        ):
            raise ValueError("completed model scope analysis requires a result object")
        if self.status is ProductModelScopeAnalysisStatus.FAILED and not self.error_code:
            raise ValueError("failed model scope analysis requires an error code")
        return self
