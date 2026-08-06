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
from app.domain.product_model_scope import (
    ProductModelScopeAnalysis,
    ProductModelScopeAnalysisStatus,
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
    model_scope_status: ProductModelScopeAnalysisStatus | None = None
    model_scope_error_code: str | None = None
    model_scope_analysis_version: int | None = None
    model_scope_result_available: bool = False
    version: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(
        cls,
        analysis: ProductScopeAnalysis,
        model_scope_analysis: ProductModelScopeAnalysis | None = None,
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
            model_scope_status=(
                model_scope_analysis.status
                if model_scope_analysis is not None
                else None
            ),
            model_scope_error_code=(
                model_scope_analysis.error_code
                if model_scope_analysis is not None
                else None
            ),
            model_scope_analysis_version=(
                model_scope_analysis.version
                if model_scope_analysis is not None
                else None
            ),
            model_scope_result_available=(
                model_scope_analysis is not None
                and model_scope_analysis.status
                is ProductModelScopeAnalysisStatus.COMPLETED
                and model_scope_analysis.result_object_key is not None
            ),
            version=analysis.version,
            created_at=analysis.created_at,
            updated_at=analysis.updated_at,
        )


class ProductModelScopeAnalysisResponse(BaseModel):
    """逐块型号范围后续任务的公开状态契约。"""

    analysis_id: UUID
    product_scope_analysis_id: UUID
    status: ProductModelScopeAnalysisStatus
    models: list[str]
    error_code: str | None
    result_available: bool
    version: int
    attempt_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(
        cls,
        analysis: ProductModelScopeAnalysis,
    ) -> "ProductModelScopeAnalysisResponse":
        return cls(
            analysis_id=analysis.id,
            product_scope_analysis_id=analysis.product_scope_analysis_id,
            status=analysis.status,
            models=list(analysis.models),
            error_code=analysis.error_code,
            result_available=(
                analysis.status is ProductModelScopeAnalysisStatus.COMPLETED
                and analysis.result_object_key is not None
            ),
            version=analysis.version,
            attempt_count=analysis.attempt_count,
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
