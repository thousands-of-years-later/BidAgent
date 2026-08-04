from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agents.product_scope_output_schemas import ProductExtractionOutput
from app.domain.product_document_scope import (
    ProductIdentity,
    ProductScopeAnalysis,
    ProductScopeAnalysisStage,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)


class ProductIdentityResponse(BaseModel):
    """API 返回的产品名称和具体型号。"""

    model_config = ConfigDict(from_attributes=True)

    name: str | None = None
    model: str | None = None


class ProductScopeAnalysisResponse(BaseModel):
    """产品文档范围分析的公开查询契约。"""

    analysis_id: UUID
    document_id: UUID
    status: ProductScopeAnalysisStatus
    machine_decision: ProductScopeDecision
    final_decision: ProductScopeDecision
    products: list[ProductIdentityResponse]
    source_stage: ProductScopeAnalysisStage | None
    page_count: int | None
    error_code: str | None
    version: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(
        cls, analysis: ProductScopeAnalysis
    ) -> "ProductScopeAnalysisResponse":
        return cls(
            analysis_id=analysis.id,
            document_id=analysis.document_id,
            status=analysis.status,
            machine_decision=analysis.machine_decision,
            final_decision=analysis.final_decision,
            products=[
                ProductIdentityResponse.model_validate(product)
                for product in analysis.products
            ],
            source_stage=analysis.source_stage,
            page_count=analysis.page_count,
            error_code=analysis.error_code,
            version=analysis.version,
            created_at=analysis.created_at,
            updated_at=analysis.updated_at,
        )


class HumanReviewProductIdentity(BaseModel):
    """人工提交的单个产品名称或具体型号。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    model: str | None = None


class ProductScopeHumanReviewRequest(BaseModel):
    """机器 UNKNOWN 后的人工最终判断。"""

    model_config = ConfigDict(extra="forbid")

    analysis_version: int = Field(ge=1)
    decision: ProductScopeDecision
    products: list[HumanReviewProductIdentity]

    @model_validator(mode="after")
    def validate_as_extraction_contract(self) -> "ProductScopeHumanReviewRequest":
        if self.decision is ProductScopeDecision.UNKNOWN:
            raise ValueError("Human review cannot submit UNKNOWN")
        # 复用机器结果的同一基数约束，避免两个入口产生不兼容数据。
        ProductExtractionOutput(
            decision=self.decision,
            products=[product.model_dump() for product in self.products],
            evidence_block_ids=[],
            reason="人工判断",
        )
        return self

    def to_output(self) -> ProductExtractionOutput:
        return ProductExtractionOutput(
            decision=self.decision,
            products=[product.model_dump() for product in self.products],
            evidence_block_ids=[],
            reason="人工判断",
        )
