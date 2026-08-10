from __future__ import annotations

import hmac
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.application.ports.product_model_scope_artifact_store import (
    ProductModelScopeArtifactStore,
)
from app.application.ports.product_repository import ProductRepository
from app.business.product_parsing.product_knowledge_chunker import (
    ProductKnowledgeChunker,
)
from app.domain.product import Product
from app.domain.product_model_scope import normalized_model_key


class ProductDocumentChunkingResult(BaseModel):
    """一次整文档分块成功后的数量摘要，不返回敏感正文。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID
    product_count: int = Field(ge=1)
    semantic_text_count: int = Field(ge=1)
    specification_count: int = Field(ge=0)


class ChunkProductDocumentHandler:
    """读取不可变型号范围产物，为同一文档全部产品原子生成知识。"""

    def __init__(
        self,
        repository: ProductRepository,
        artifact_store: ProductModelScopeArtifactStore,
        chunker: ProductKnowledgeChunker,
    ) -> None:
        self._repository = repository
        self._artifact_store = artifact_store
        self._chunker = chunker

    async def execute(self, document_id: UUID) -> ProductDocumentChunkingResult:
        products = await self._repository.list_by_document(document_id)
        if not products:
            raise ValueError("document does not contain persisted products")
        source_keys = {product.source_object_key for product in products}
        source_hashes = {product.source_hash for product in products}
        if len(source_keys) != 1 or len(source_hashes) != 1:
            raise ValueError("document products must share one source artifact")
        if any(product.model is None for product in products):
            raise ValueError("product model whitelist requires concrete product models")

        source_key = next(iter(source_keys))
        expected_source_hash = next(iter(source_hashes))
        loaded = await self._artifact_store.load_scoped_document(source_key)
        if not hmac.compare_digest(loaded.source_hash, expected_source_hash):
            raise ValueError("product source artifact hash does not match persisted hash")
        try:
            artifact_document_id = UUID(loaded.document.document_id)
        except ValueError as error:
            raise ValueError("scoped document contains an invalid document id") from error
        if artifact_document_id != document_id:
            raise ValueError("scoped document id does not match persisted products")

        products_by_key: dict[str, Product] = {}
        for product in products:
            model = product.model
            if model is None:
                raise ValueError("product model whitelist requires concrete product models")
            key = normalized_model_key(model)
            if key in products_by_key:
                raise ValueError("document contains duplicate normalized product models")
            products_by_key[key] = product
        whitelist_keys = {
            normalized_model_key(model): model for model in loaded.document.models
        }
        if set(products_by_key) != set(whitelist_keys):
            raise ValueError("products must match scoped document model whitelist exactly")
        product_ids_by_model = {
            model: products_by_key[key].id
            for key, model in whitelist_keys.items()
        }

        knowledge = self._chunker.build(loaded.document, product_ids_by_model)
        await self._repository.replace_document_knowledge(document_id, knowledge)
        return ProductDocumentChunkingResult(
            document_id=document_id,
            product_count=len(knowledge),
            semantic_text_count=sum(len(item.semantic_texts) for item in knowledge),
            specification_count=sum(len(item.specifications) for item in knowledge),
        )
