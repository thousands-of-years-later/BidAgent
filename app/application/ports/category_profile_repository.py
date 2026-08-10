from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from app.domain.category_profile import (
    CategoryBoundary,
    CategoryBoundaryData,
    CategoryEmbeddingMetadata,
    CategoryProfile,
    CategoryProfileData,
)
from app.domain.vector_index import CategoryEmbeddingWorkItem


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
        *,
        worker_id: str | None = None,
        generation: int | None = None,
    ) -> CategoryProfile: ...

    async def mark_embedding_failed(
        self,
        category_id: UUID,
        *,
        worker_id: str | None = None,
        generation: int | None = None,
    ) -> None: ...

    async def claim_next_embedding(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> CategoryEmbeddingWorkItem | None: ...

    async def renew_embedding_lease(
        self,
        category_id: UUID,
        worker_id: str,
        generation: int,
        lease_until: datetime,
    ) -> bool: ...

    async def release_embedding_lease(
        self,
        category_id: UUID,
        worker_id: str,
        generation: int,
    ) -> bool: ...

    async def mark_embedding_not_applicable(
        self,
        category_id: UUID,
        *,
        worker_id: str,
        generation: int,
    ) -> CategoryProfile: ...
