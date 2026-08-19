from __future__ import annotations

from typing import Protocol, runtime_checkable
from uuid import UUID

from app.domain.product import ProductSemanticText
from app.domain.product_profile import ProductSemanticCandidate


@runtime_checkable
class ProductSemanticRetriever(Protocol):
    """在原 Product 全文 ES 索引上执行 BM25 与 kNN 混合召回。"""

    async def hybrid_retrieve(
        self,
        *,
        product_id: UUID,
        expected_documents: tuple[ProductSemanticText, ...],
        bm25_query: str,
        vector_query: str,
        query_vector: tuple[float, ...],
        top_k: int,
        vector_min_similarity: float,
    ) -> tuple[ProductSemanticCandidate, ...]: ...
