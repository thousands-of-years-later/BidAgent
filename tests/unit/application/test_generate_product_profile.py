from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
import httpx

from app.agents.product_profile_output_schemas import ProductProfileExtractionOutput
from app.application.generate_product_profile import (
    GenerateProductProfileHandler,
    SyncProductProfileEmbeddingHandler,
)
from app.application.sync_embeddings import EmbeddingSyncOutcome
from app.domain.product import (
    Product,
    ProductEmbeddingStatus,
    ProductSemanticText,
    ProductSourceReference,
    ProductStatus,
)
from app.domain.product_profile import (
    PRODUCT_PROFILE_UNKNOWN_CONTENT,
    ProductProfile,
    ProductProfileAspect,
    ProductProfileFeature,
    ProductProfileFailureStage,
    ProductProfileStatus,
    ProductProfileWorkItem,
    ProductSemanticCandidate,
    RerankResult,
    build_product_profile_source_fingerprint,
)
from app.agents.product_profile_prompts import (
    PRODUCT_PROFILE_BM25_QUERIES,
    PRODUCT_PROFILE_VECTOR_QUERIES,
)
from app.shared.constants import DEFAULT_EMBEDDING_DIMENSION
from app.domain.vector_index import VectorWriteResult


NOW = datetime(2026, 8, 11, tzinfo=UTC)
VECTOR = tuple(0.01 for _ in range(DEFAULT_EMBEDDING_DIMENSION))


def _work_item() -> ProductProfileWorkItem:
    product_id = uuid4()
    product = Product(
        id=product_id,
        document_id=uuid4(),
        name="多参数监护仪",
        model="M1",
        source_object_key="product-scope/test.json",
        source_hash="f" * 64,
        status=ProductStatus.NOT_DONE,
        embedding_status=ProductEmbeddingStatus.DONE,
        created_at=NOW,
        updated_at=NOW,
    )
    semantic = ProductSemanticText(
        id=uuid4(),
        product_id=product_id,
        sequence_no=1,
        semantic_text="正文：支持连续心电监测",
        source_refs=(
            ProductSourceReference(block_id="b1", source_pointer="/blocks/1"),
        ),
        es_document_id=f"product-semantic:{product_id}:1",
        embedding_status=ProductEmbeddingStatus.DONE,
        embedding_generation=2,
        embedded_at=NOW,
        created_at=NOW,
        updated_at=NOW,
    )
    profile = ProductProfile(
        id=uuid4(),
        product=product,
        status=ProductProfileStatus.DIRTY,
        generation=3,
        created_at=NOW,
        updated_at=NOW,
    )
    semantics = (semantic,)
    return ProductProfileWorkItem(
        profile=profile,
        semantic_texts=semantics,
        source_fingerprint=build_product_profile_source_fingerprint(semantics),
    )


class FakeEmbeddingClient:
    def __init__(self) -> None:
        self.inputs = ()

    async def embed_texts(self, texts):
        self.inputs = texts
        return tuple(VECTOR for _ in texts)


class FakeRetriever:
    def __init__(self, work_item: ProductProfileWorkItem) -> None:
        self.work_item = work_item
        self.calls = []

    async def hybrid_retrieve(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs["bm25_query"] == "适用对象":
            return ()
        semantic = self.work_item.semantic_texts[0]
        return (
            ProductSemanticCandidate(
                document_id=semantic.es_document_id,
                sequence_no=semantic.sequence_no,
                semantic_text=semantic.semantic_text,
                source_hash=semantic.source_hash,
                generation=semantic.embedding_generation,
                bm25_score=1.0,
                vector_similarity=0.8,
            ),
        )


class FakeReranker:
    model_name = "rerank-test"

    async def rerank(self, *, query, documents, top_n):
        return tuple(RerankResult(index=index, score=0.9) for index, _ in enumerate(documents))


class FakeExtractor:
    model_name = "deepseek-test"

    def __init__(self) -> None:
        self.calls = []

    async def extract(self, **kwargs):
        self.calls.append(kwargs)
        return ProductProfileExtractionOutput(
            content=f"{kwargs['aspect'].value}画像",
            evidence_document_ids=[kwargs["candidates"][0].document_id],
        )


class FakeRepository:
    def __init__(self) -> None:
        self.saved = None
        self.released = None
        self.failed = None

    async def save_extracted_profile(self, profile_id, **kwargs):
        self.saved = (profile_id, kwargs)
        return None

    async def release_lease(self, profile_id, worker_id, generation):
        self.released = (profile_id, worker_id, generation)
        return True

    async def mark_failed(self, profile_id, **kwargs):
        self.failed = (profile_id, kwargs)


class RetryableEmbeddingClient:
    async def embed_texts(self, texts):
        request = httpx.Request("POST", "https://embedding.example.test/embeddings")
        raise httpx.ConnectError("temporary connection failure", request=request)


class PermanentReranker:
    model_name = "rerank-test"

    async def rerank(self, *, query, documents, top_n):
        raise ValueError("invalid rerank response")


@pytest.mark.asyncio
async def test_generate_profile_uses_fixed_queries_top_five_and_unknown_fallback() -> None:
    work_item = _work_item()
    embedding = FakeEmbeddingClient()
    retriever = FakeRetriever(work_item)
    extractor = FakeExtractor()
    repository = FakeRepository()
    handler = GenerateProductProfileHandler(
        repository=repository,
        embedding_client=embedding,
        retriever=retriever,
        reranker=FakeReranker(),
        extractor=extractor,
        rerank_min_score=0.2,
    )

    await handler.execute(work_item, "worker-1")

    assert embedding.inputs == tuple(PRODUCT_PROFILE_VECTOR_QUERIES.values())
    assert [call["bm25_query"] for call in retriever.calls] == list(
        PRODUCT_PROFILE_BM25_QUERIES.values()
    )
    assert [call["vector_query"] for call in retriever.calls] == list(
        PRODUCT_PROFILE_VECTOR_QUERIES.values()
    )
    assert len(extractor.calls) == 4
    saved_features = repository.saved[1]["features"]
    assert len(saved_features) == 5
    target = next(
        item for item in saved_features if item.aspect is ProductProfileAspect.适用对象
    )
    assert target.content == PRODUCT_PROFILE_UNKNOWN_CONTENT
    assert target.has_content is False


@pytest.mark.asyncio
async def test_generate_profile_releases_lease_for_retryable_query_embedding_failure() -> None:
    work_item = _work_item()
    repository = FakeRepository()
    handler = GenerateProductProfileHandler(
        repository=repository,
        embedding_client=RetryableEmbeddingClient(),
        retriever=FakeRetriever(work_item),
        reranker=FakeReranker(),
        extractor=FakeExtractor(),
    )

    outcome = await handler.execute(work_item, "worker-1")

    assert outcome is EmbeddingSyncOutcome.RETRYABLE_FAILURE
    assert repository.released == (
        work_item.profile.id,
        "worker-1",
        work_item.profile.generation,
    )
    assert repository.failed is None


@pytest.mark.asyncio
async def test_generate_profile_marks_permanent_rerank_contract_failure() -> None:
    work_item = _work_item()
    repository = FakeRepository()
    handler = GenerateProductProfileHandler(
        repository=repository,
        embedding_client=FakeEmbeddingClient(),
        retriever=FakeRetriever(work_item),
        reranker=PermanentReranker(),
        extractor=FakeExtractor(),
    )

    outcome = await handler.execute(work_item, "worker-1")

    assert outcome is EmbeddingSyncOutcome.PERMANENT_FAILURE
    assert repository.released is None
    assert repository.failed[0] == work_item.profile.id
    assert repository.failed[1]["stage"] is ProductProfileFailureStage.RERANK
    assert repository.failed[1]["error_code"] == "ValueError"


class FakeProfileVectorRepository:
    def __init__(self) -> None:
        self.metadata = None

    async def save_embedding_metadata(self, profile_id, metadata, **kwargs):
        self.metadata = (profile_id, metadata, kwargs)
        return None

    async def release_lease(self, *args, **kwargs):
        raise AssertionError("successful vector sync must not release as failure")

    async def mark_failed(self, *args, **kwargs):
        raise AssertionError("successful vector sync must not mark failed")


class FakeProfileVectorIndex:
    def __init__(self) -> None:
        self.documents = ()

    async def upsert_product_profile_documents(self, documents):
        self.documents = documents
        return tuple(
            VectorWriteResult(document_id=item.document_id, succeeded=True)
            for item in documents
        )


@pytest.mark.asyncio
async def test_sync_profile_embedding_writes_six_separate_documents() -> None:
    dirty = _work_item()
    feature_values = tuple(
        ProductProfileFeature(
            id=uuid4(),
            profile_id=dirty.profile.id,
            aspect=aspect,
            content=f"{aspect.value}画像",
            has_content=True,
            evidence_document_ids=(dirty.semantic_texts[0].es_document_id,),
            created_at=NOW,
            updated_at=NOW,
        )
        for aspect in ProductProfileAspect
    )
    profile = dirty.profile.model_copy(
        update={
            "status": ProductProfileStatus.VECTOR_DIRTY,
            "source_fingerprint": dirty.source_fingerprint,
            "comprehensive_text": "已生成",
            "features": feature_values,
        }
    )
    work_item = dirty.model_copy(update={"profile": profile})
    embedding = FakeEmbeddingClient()
    repository = FakeProfileVectorRepository()
    vector_index = FakeProfileVectorIndex()
    handler = SyncProductProfileEmbeddingHandler(
        repository=repository,
        embedding_client=embedding,
        vector_index=vector_index,
    )

    await handler.execute(work_item, "worker-1")

    assert len(embedding.inputs) == 6
    assert len(vector_index.documents) == 6
    assert {item.vector_type.value for item in vector_index.documents} == {
        "功能",
        "用途",
        "适用场景",
        "适用对象",
        "核心技术",
        "综合画像",
    }
    assert len(repository.metadata[1]) == 6
