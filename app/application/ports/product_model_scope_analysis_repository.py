from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from app.domain.product_model_scope import ProductModelScopeAnalysis


@runtime_checkable
class ProductModelScopeAnalysisRepository(Protocol):
    """多型号文档逐块适用范围任务的持久化端口。"""

    async def create_or_get(
        self,
        product_scope_analysis_id: UUID,
        models: tuple[str, ...],
    ) -> ProductModelScopeAnalysis: ...

    async def get_by_id(
        self,
        analysis_id: UUID,
    ) -> ProductModelScopeAnalysis | None: ...

    async def get_by_product_scope_analysis_id(
        self,
        product_scope_analysis_id: UUID,
    ) -> ProductModelScopeAnalysis | None: ...

    async def complete(
        self,
        analysis_id: UUID,
        result_object_key: str,
    ) -> ProductModelScopeAnalysis: ...

    async def retry_failed(self, analysis_id: UUID) -> ProductModelScopeAnalysis: ...

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> ProductModelScopeAnalysis | None: ...

    async def mark_failed(self, analysis_id: UUID, error_code: str) -> None: ...

    async def renew_lease(
        self,
        analysis_id: UUID,
        worker_id: str,
        lease_until: datetime,
    ) -> bool: ...
