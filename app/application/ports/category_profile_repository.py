from __future__ import annotations

from typing import Protocol, runtime_checkable
from uuid import UUID

from app.domain.category_profile import (
    CategoryBoundary,
    CategoryBoundaryData,
    CategoryEmbeddingMetadata,
    CategoryProfile,
    CategoryProfileData,
)


@runtime_checkable
class CategoryProfileRepository(Protocol):
    """类别当前数据、边界与 Elasticsearch 向量元数据的持久化端口。"""

    async def create(self, data: CategoryProfileData) -> CategoryProfile: ...

    async def get_by_id(self, category_id: UUID) -> CategoryProfile | None: ...

    async def get_by_name(self, name: str) -> CategoryProfile | None: ...

    async def update(
        self,
        category_id: UUID,
        data: CategoryProfileData,
    ) -> CategoryProfile: ...

    async def save_boundary(
        self,
        data: CategoryBoundaryData,
    ) -> CategoryBoundary: ...

    async def get_boundary(
        self,
        category_a_id: UUID,
        category_b_id: UUID,
    ) -> CategoryBoundary | None: ...

    async def replace_embedding_metadata(
        self,
        category_id: UUID,
        metadata: tuple[CategoryEmbeddingMetadata, ...],
    ) -> CategoryProfile: ...

    async def mark_embedding_failed(self, category_id: UUID) -> None: ...
