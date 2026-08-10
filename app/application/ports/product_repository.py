from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from app.domain.product import (
    Product,
    ProductData,
    ProductKnowledgeData,
    ProductSemanticText,
    ProductSemanticTextData,
    ProductSpecification,
    ProductSpecificationData,
)
from app.domain.vector_index import ProductEmbeddingWorkItem


@runtime_checkable
class ProductRepository(Protocol):
    """文档版本产品、统一语义文本及 KV 参数的持久化端口。"""

    async def create_products_from_document(
        self,
        products: tuple[ProductData, ...],
    ) -> tuple[Product, ...]: ...

    async def get_by_id(self, product_id: UUID) -> Product | None: ...

    async def list_by_document(self, document_id: UUID) -> tuple[Product, ...]: ...

    async def replace_document_knowledge(
        self,
        document_id: UUID,
        knowledge: tuple[ProductKnowledgeData, ...],
    ) -> tuple[ProductKnowledgeData, ...]: ...

    async def replace_semantic_texts(
        self,
        product_id: UUID,
        semantic_texts: tuple[ProductSemanticTextData, ...],
    ) -> tuple[ProductSemanticText, ...]: ...

    async def get_semantic_texts(
        self,
        product_id: UUID,
    ) -> tuple[ProductSemanticText, ...]: ...

    async def replace_specifications(
        self,
        product_id: UUID,
        specifications: tuple[ProductSpecificationData, ...],
    ) -> tuple[ProductSpecification, ...]: ...

    async def get_specifications(
        self,
        product_id: UUID,
    ) -> tuple[ProductSpecification, ...]: ...

    async def mark_embedding_ready(
        self,
        product_id: UUID,
        *,
        sequence_no: int,
        source_hash: str,
        worker_id: str | None = None,
        generation: int | None = None,
    ) -> Product: ...

    async def mark_embedding_failed(
        self,
        product_id: UUID,
        *,
        sequence_no: int,
        error_code: str,
        worker_id: str | None = None,
        generation: int | None = None,
    ) -> Product: ...

    async def claim_embedding_batch(
        self,
        worker_id: str,
        lease_until: datetime,
        *,
        limit: int,
    ) -> tuple[ProductEmbeddingWorkItem, ...]: ...

    async def renew_embedding_leases(
        self,
        semantic_text_ids: tuple[UUID, ...],
        worker_id: str,
        lease_until: datetime,
    ) -> int: ...

    async def release_embedding_leases(
        self,
        semantic_text_ids: tuple[UUID, ...],
        worker_id: str,
    ) -> int: ...
