from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.document_ir import DocumentBlockType
from app.domain.product_document_scope import ProductScopeDecision


IDENTITY_WHITESPACE_PATTERN = re.compile(r"\s+")
# 每轮候选筛选最多返回 3 个候选；数组中的顺序即正文判断优先级。
MAX_EVIDENCE_CANDIDATE_SELECTION_COUNT = 3


class ExtractedProductIdentity(BaseModel):
    """LLM 从证据中逐字提取的产品名称或具体型号。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    model: str | None = None

    @field_validator("name", "model", mode="before")
    @classmethod
    def strip_optional_text(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @model_validator(mode="after")
    def require_name_or_model(self) -> "ExtractedProductIdentity":
        if self.name is None and self.model is None:
            raise ValueError("product identity requires a name or model")
        return self

    def normalized_key(self) -> str:
        """生成仅用于去重的键，保留响应里的原始展示文本。"""
        value = self.model or self.name or ""
        return IDENTITY_WHITESPACE_PATTERN.sub("", value).casefold()


class ProductExtractionOutput(BaseModel):
    """标题判断和证据提取共用的严格 JSON 结果。"""

    model_config = ConfigDict(extra="forbid")

    decision: ProductScopeDecision
    products: list[ExtractedProductIdentity]
    evidence_block_ids: list[str]
    reason: str

    @model_validator(mode="after")
    def enforce_business_cardinality(self) -> "ProductExtractionOutput":
        product_count = len(self.products)
        unique_product_count = len(
            {product.normalized_key() for product in self.products}
        )
        if self.decision is ProductScopeDecision.UNKNOWN:
            if product_count != 0:
                raise ValueError("UNKNOWN must not contain products")
            return self
        if self.decision is ProductScopeDecision.SINGLE:
            if product_count != 1:
                raise ValueError("SINGLE requires exactly one product")
            return self
        if product_count < 2 or unique_product_count < 2:
            raise ValueError("MULTIPLE requires at least two distinct products")
        if any(product.model is None for product in self.products):
            raise ValueError("MULTIPLE requires a concrete model for every product")
        return self


class EvidenceCandidate(BaseModel):
    """交给 LLM 判断是否有价值的标题或目录候选。"""

    model_config = ConfigDict(extra="forbid")

    block_id: str
    block_type: DocumentBlockType
    text: str
    physical_page_number: int | None = None
    document_order: int = 1
    level: int | None = None


class SelectedEvidenceCandidate(BaseModel):
    """LLM 只能从输入白名单中选择的候选引用。"""

    model_config = ConfigDict(extra="forbid")

    block_id: str
    block_type: DocumentBlockType


class CandidateSelectionOutput(BaseModel):
    """候选筛选阶段的 JSON 输出。"""

    model_config = ConfigDict(extra="forbid")

    selected: list[SelectedEvidenceCandidate] = Field(
        max_length=MAX_EVIDENCE_CANDIDATE_SELECTION_COUNT
    )
    reason: str

    @model_validator(mode="after")
    def require_distinct_selected_candidates(self) -> "CandidateSelectionOutput":
        """同一候选只能占用一个优先级，避免重复发送相同正文。"""
        selected_keys = {
            (candidate.block_id, candidate.block_type) for candidate in self.selected
        }
        if len(selected_keys) != len(self.selected):
            raise ValueError("selected evidence candidates must be distinct")
        return self
