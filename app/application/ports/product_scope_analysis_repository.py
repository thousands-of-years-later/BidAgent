from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from app.agents.product_scope_output_schemas import ProductExtractionOutput
from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.product_document_scope import (
    ProductScopeAnalysis,
    ProductScopeAnalysisStage,
    ProductScopeAnalysisStatus,
)


@runtime_checkable
class ProductScopeAnalysisRepository(Protocol):
    """异步产品范围分析及证据步骤的持久化端口。"""

    async def create_or_get(self, document_id: UUID) -> ProductScopeAnalysis: ...

    async def get_by_id(self, analysis_id: UUID) -> ProductScopeAnalysis | None: ...

    async def get_by_document_id(
        self, document_id: UUID
    ) -> ProductScopeAnalysis | None: ...

    async def set_status(
        self,
        analysis_id: UUID,
        status: ProductScopeAnalysisStatus,
    ) -> ProductScopeAnalysis: ...

    async def save_parse_artifacts(
        self,
        analysis_id: UUID,
        artifacts: ParsedDocumentArtifacts,
    ) -> ProductScopeAnalysis: ...

    async def record_step(
        self,
        analysis_id: UUID,
        stage: ProductScopeAnalysisStage,
        candidate_block_ids: list[str],
        output: ProductExtractionOutput,
    ) -> None: ...

    async def complete(
        self,
        analysis_id: UUID,
        stage: ProductScopeAnalysisStage,
        output: ProductExtractionOutput,
    ) -> ProductScopeAnalysis: ...

    async def require_human_review(
        self,
        analysis_id: UUID,
    ) -> ProductScopeAnalysis: ...

    async def save_human_review(
        self,
        analysis_id: UUID,
        expected_version: int,
        output: ProductExtractionOutput,
    ) -> ProductScopeAnalysis: ...

    async def retry_failed(self, analysis_id: UUID) -> ProductScopeAnalysis: ...

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> ProductScopeAnalysis | None: ...

    async def mark_failed(self, analysis_id: UUID, error_code: str) -> None: ...

    async def renew_lease(
        self,
        analysis_id: UUID,
        worker_id: str,
        lease_until: datetime,
    ) -> bool: ...
