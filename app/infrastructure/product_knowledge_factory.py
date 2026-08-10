from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.application.chunk_product_document import ChunkProductDocumentHandler
from app.business.product_parsing.product_knowledge_chunker import (
    ProductKnowledgeChunker,
)
from app.infrastructure.db.repositories.product_repository import (
    SqlAlchemyProductRepository,
)
from app.infrastructure.storage.minio_factory import build_minio_object_storage
from app.infrastructure.storage.product_model_scope_artifact_store import (
    MinioProductModelScopeArtifactStore,
)
from app.infrastructure.tokenization.qwen3_token_counter import Qwen3TokenCounter
from app.shared.config import Settings
from app.shared.constants import PRODUCT_CHUNK_TOKENIZER_SHA256


def build_chunk_product_document_handler(
    session: AsyncSession,
    settings: Settings,
) -> ChunkProductDocumentHandler:
    """为已有产品记录组装同步应用用例；调用方负责决定执行时机。"""
    artifact_store = MinioProductModelScopeArtifactStore(
        storage=build_minio_object_storage(settings),
        spooled_memory_bytes=settings.model_scope_spooled_memory_bytes,
        max_artifact_bytes=settings.model_scope_max_artifact_bytes,
    )
    token_counter = Qwen3TokenCounter(
        tokenizer_path=settings.product_chunk_tokenizer_path,
        expected_sha256=PRODUCT_CHUNK_TOKENIZER_SHA256,
    )
    return ChunkProductDocumentHandler(
        SqlAlchemyProductRepository(session),
        artifact_store,
        ProductKnowledgeChunker(token_counter),
    )
