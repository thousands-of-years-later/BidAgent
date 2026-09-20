from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from app.domain.product import (
    ProductEmbeddingStatus,
    ProductSemanticText,
    ProductSourceReference,
    calculate_source_hash,
)
from app.domain.product_profile import ProductSemanticCandidate
from app.infrastructure.search.compliance_product_evidence_retriever import (
    HybridComplianceProductEvidenceRetriever,
)


PRODUCT_ID = UUID("00000000-0000-0000-0000-000000000001")
SEMANTIC_ID = UUID("00000000-0000-0000-0000-000000000002")
SEMANTIC_TEXT = "本产品支持远程控制"
SOURCE_HASH = calculate_source_hash(SEMANTIC_TEXT)


class ProductRepositoryStub:
    async def get_semantic_texts(self, product_id):
        assert product_id == PRODUCT_ID
        timestamp = datetime(2026, 1, 1, tzinfo=UTC)
        return (
            ProductSemanticText(
                id=SEMANTIC_ID,
                product_id=PRODUCT_ID,
                sequence_no=1,
                semantic_text=SEMANTIC_TEXT,
                source_refs=(
                    ProductSourceReference(
                        block_id="b1",
                        source_pointer="blocks/1",
                    ),
                ),
                es_document_id="product-semantic:1:1",
                embedding_status=ProductEmbeddingStatus.DONE,
                embedding_generation=1,
                embedded_at=timestamp,
                created_at=timestamp,
                updated_at=timestamp,
            ),
        )


class EmbeddingStub:
    async def embed_texts(self, texts):
        assert texts == ("远程控制",)
        return ((0.1, 0.2),)


class RetrieverStub:
    async def hybrid_retrieve(self, **kwargs):
        assert kwargs["product_id"] == PRODUCT_ID
        return (
            ProductSemanticCandidate(
                document_id="product-semantic:1:1",
                sequence_no=1,
                semantic_text=SEMANTIC_TEXT,
                source_hash=SOURCE_HASH,
                generation=1,
                bm25_score=1.0,
            ),
        )


@pytest.mark.asyncio
async def test_hybrid_retrieval_maps_only_current_pg_sources_to_evidence_ids() -> None:
    retriever = HybridComplianceProductEvidenceRetriever(
        product_repository=ProductRepositoryStub(),
        semantic_retriever=RetrieverStub(),
        embedding_client=EmbeddingStub(),
        top_k=5,
        vector_min_similarity=0.2,
    )

    result = await retriever.search(product_id=PRODUCT_ID, query="远程控制")

    assert result[0].source_id == SEMANTIC_ID
    assert result[0].text == SEMANTIC_TEXT
    assert result[0].source_pointer == "blocks/1"
