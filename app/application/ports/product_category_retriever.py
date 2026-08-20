from __future__ import annotations

from typing import Mapping, Protocol, runtime_checkable
from uuid import UUID

from app.domain.product_category_classification import (
    CategoryAspectSimilarity,
    ClassificationCategoryVectorReference,
)
from app.domain.product_profile import (
    ProductProfileAspect,
    ProductProfileEmbeddingMetadata,
)
from app.domain.product import ProductSemanticText
from app.domain.product import ProductSemanticText


@runtime_checkable
class ProductCategoryRetriever(Protocol):
    """读取 Product 五画像向量，并在七类同名画像中执行五路 kNN。"""

    async def load_product_profile_vectors(
        self,
        *,
        product_id: UUID,
        expected_embeddings: tuple[ProductProfileEmbeddingMetadata, ...],
    ) -> dict[ProductProfileAspect, tuple[float, ...]]: ...

    async def retrieve_category_similarities(
        self,
        *,
        query_vectors: Mapping[ProductProfileAspect, tuple[float, ...]],
        expected_vectors: tuple[ClassificationCategoryVectorReference, ...],
    ) -> tuple[CategoryAspectSimilarity, ...]: ...

    async def sync_product_category_projection(
        self,
        *,
        product_id: UUID,
        category_id: UUID | None,
        semantic_texts: tuple[ProductSemanticText, ...],
        profile_embeddings: tuple[ProductProfileEmbeddingMetadata, ...],
    ) -> None: ...

    async def sync_product_category_projection(
        self,
        *,
        product_id: UUID,
        category_id: UUID | None,
        semantic_texts: tuple[ProductSemanticText, ...],
        profile_embeddings: tuple[ProductProfileEmbeddingMetadata, ...],
    ) -> None: ...
