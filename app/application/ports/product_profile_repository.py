from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from app.domain.product_profile import (
    ProductProfile,
    ProductProfileEmbeddingMetadata,
    ProductProfileFailureStage,
    ProductProfileFeatureData,
    ProductProfileWorkItem,
)


@runtime_checkable
class ProductProfileRepository(Protocol):
    """Product 当前画像、生成租约和 ES 向量元数据持久化端口。"""

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> ProductProfileWorkItem | None: ...

    async def save_extracted_profile(
        self,
        profile_id: UUID,
        *,
        worker_id: str,
        generation: int,
        source_fingerprint: str,
        features: tuple[ProductProfileFeatureData, ...],
        extractor_model: str,
        rerank_model: str,
        prompt_version: str,
    ) -> ProductProfile: ...

    async def save_embedding_metadata(
        self,
        profile_id: UUID,
        metadata: tuple[ProductProfileEmbeddingMetadata, ...],
        *,
        worker_id: str,
        generation: int,
        source_fingerprint: str,
    ) -> ProductProfile: ...

    async def renew_lease(
        self,
        profile_id: UUID,
        worker_id: str,
        generation: int,
        lease_until: datetime,
    ) -> bool: ...

    async def release_lease(
        self,
        profile_id: UUID,
        worker_id: str,
        generation: int,
    ) -> bool: ...

    async def mark_failed(
        self,
        profile_id: UUID,
        *,
        worker_id: str,
        generation: int,
        stage: ProductProfileFailureStage,
        error_code: str,
    ) -> None: ...
