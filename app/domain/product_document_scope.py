from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator


class ProductScopeDecision(StrEnum):
    """一份产品文档覆盖产品数量的确定性结论。"""

    SINGLE = "SINGLE"
    MULTIPLE = "MULTIPLE"
    UNKNOWN = "UNKNOWN"


class ProductScopeAnalysisStatus(StrEnum):
    """产品范围分析任务的持久化状态。"""

    QUEUED = "QUEUED"
    TITLE_ANALYZING = "TITLE_ANALYZING"
    PARSING = "PARSING"
    FIRST_10_ANALYZING = "FIRST_10_ANALYZING"
    FIRST_20_ANALYZING = "FIRST_20_ANALYZING"
    FIRST_10_STRUCTURE_ANALYZING = "FIRST_10_STRUCTURE_ANALYZING"
    FIRST_20_STRUCTURE_ANALYZING = "FIRST_20_STRUCTURE_ANALYZING"
    FIRST_30_STRUCTURE_ANALYZING = "FIRST_30_STRUCTURE_ANALYZING"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ProductScopeAnalysisStage(StrEnum):
    """产生产品范围结论的证据阶段。"""

    DOCUMENT_TITLE = "DOCUMENT_TITLE"
    FIRST_10_PAGES = "FIRST_10_PAGES"
    FIRST_20_PAGES = "FIRST_20_PAGES"
    FIRST_10_STRUCTURE_UNITS = "FIRST_10_STRUCTURE_UNITS"
    FIRST_20_STRUCTURE_UNITS = "FIRST_20_STRUCTURE_UNITS"
    FIRST_30_STRUCTURE_UNITS = "FIRST_30_STRUCTURE_UNITS"
    HUMAN_REVIEW = "HUMAN_REVIEW"


class ProductIdentity(BaseModel):
    """最终持久化的产品名称和型号。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str | None = None
    model: str | None = None

    @model_validator(mode="after")
    def require_identity(self) -> "ProductIdentity":
        if not (self.name and self.name.strip()) and not (self.model and self.model.strip()):
            raise ValueError("product identity requires a name or model")
        return self

    def normalized_key(self) -> str:
        """返回大小写和空白不敏感的去重键。"""
        value = self.model or self.name or ""
        return "".join(value.split()).casefold()


class ProductScopeAnalysis(BaseModel):
    """产品文档异步范围分析的查询快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    document_id: UUID
    status: ProductScopeAnalysisStatus
    machine_decision: ProductScopeDecision = ProductScopeDecision.UNKNOWN
    final_decision: ProductScopeDecision = ProductScopeDecision.UNKNOWN
    products: tuple[ProductIdentity, ...] = ()
    source_stage: ProductScopeAnalysisStage | None = None
    page_count: int | None = None
    middle_json_object_key: str | None = None
    content_list_object_key: str | None = None
    document_ir_object_key: str | None = None
    error_code: str | None = None
    version: int
    created_at: datetime
    updated_at: datetime
