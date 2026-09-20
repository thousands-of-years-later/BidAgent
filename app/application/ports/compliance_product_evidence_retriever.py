from __future__ import annotations

from typing import Protocol, runtime_checkable
from uuid import UUID

from app.domain.bid_device_product_compliance import ProductEvidenceSnippet


@runtime_checkable
class ComplianceProductEvidenceRetriever(Protocol):
    async def search(
        self,
        *,
        product_id: UUID,
        query: str,
    ) -> tuple[ProductEvidenceSnippet, ...]: ...

