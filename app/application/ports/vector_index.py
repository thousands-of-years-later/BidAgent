from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.domain.category_profile import CategoryProfile
from app.domain.vector_index import (
    CategoryVectorDocument,
    ProductProfileVectorDocument,
    ProductVectorDocument,
    VectorWriteResult,
)


@runtime_checkable
class VectorIndex(Protocol):
    """类别和 Product 的 Elasticsearch 全文加向量投影端口。"""

    async def ensure_indices(self) -> None: ...

    async def upsert_category_documents(
        self,
        documents: tuple[CategoryVectorDocument, ...],
    ) -> tuple[VectorWriteResult, ...]: ...

    async def deactivate_category_documents(
        self,
        category: CategoryProfile,
    ) -> tuple[VectorWriteResult, ...]: ...

    async def upsert_product_documents(
        self,
        documents: tuple[ProductVectorDocument, ...],
    ) -> tuple[VectorWriteResult, ...]: ...

    async def upsert_product_profile_documents(
        self,
        documents: tuple[ProductProfileVectorDocument, ...],
    ) -> tuple[VectorWriteResult, ...]: ...
