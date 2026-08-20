from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.application.sync_embeddings import (
    EmbeddingSyncOutcome,
    SyncCategoryEmbeddingHandler,
    SyncProductEmbeddingBatchHandler,
)
from app.domain.category_profile import (
    CategoryEmbeddingStatus,
    CategoryEmbeddingSource,
    CategorySemantic,
    CategorySemanticAspect,
    CategoryProfile,
    CategoryStatus,
    CategoryVectorType,
    build_category_embedding_sources,
)
from app.domain.product import (
    Product,
    ProductEmbeddingStatus,
    ProductSemanticText,
    ProductSourceReference,
    ProductStatus,
)
from app.domain.vector_index import (
    CategoryEmbeddingWorkItem,
    ProductEmbeddingWorkItem,
    VectorWriteResult,
)
from app.shared.constants import DEFAULT_EMBEDDING_DIMENSION


NOW = datetime(2026, 8, 10, tzinfo=UTC)
VECTOR = tuple(0.01 for _ in range(DEFAULT_EMBEDDING_DIMENSION))


def _category(status: CategoryStatus = CategoryStatus.DONE) -> CategoryProfile:
    return CategoryProfile(
        id=uuid4(),
        name="心电监护设备",
        category_level=1,
        definition="用于连续采集心电信号",
        status=status,
        embedding_status=CategoryEmbeddingStatus.NOT_DONE,
        embedding_generation=3,
        semantics=(
            CategorySemantic(aspect=CategorySemanticAspect.功能, content="1.采集 ECG：采集心电信号。"),
            CategorySemantic(aspect=CategorySemanticAspect.用途, content="1.心电监测：持续观察。"),
            CategorySemantic(aspect=CategorySemanticAspect.适用场景, content="1.ICU：重症监护。"),
            CategorySemantic(aspect=CategorySemanticAspect.适用对象, content="1.患者：受检人群。"),
            CategorySemantic(aspect=CategorySemanticAspect.核心技术, content="1.十二导联：同步采集。"),
        ),
        created_at=NOW,
        updated_at=NOW,
    )


def _category_sources(
    category: CategoryProfile,
) -> tuple[CategoryEmbeddingSource, ...]:
    return tuple(
        CategoryEmbeddingSource(vector_type=vector_type, content=content)
        for vector_type, content in build_category_embedding_sources(
            category.data
        ).items()
    )


def _product_work_item() -> ProductEmbeddingWorkItem:
    product_id = uuid4()
    return ProductEmbeddingWorkItem(
        product=Product(
            id=product_id,
            category_id=None,
            category_level=None,
            document_id=uuid4(),
            name="心电图机",
            model="M1",
            source_object_key="product-scope/test/document.json",
            source_hash="a" * 64,
            status=ProductStatus.DONE,
            embedding_status=ProductEmbeddingStatus.NOT_DONE,
            created_at=NOW,
            updated_at=NOW,
        ),
        semantic_text=ProductSemanticText(
            id=uuid4(),
            product_id=product_id,
            sequence_no=1,
            semantic_text="标题路径：参数\n\n正文：采样率 1000Hz",
            source_refs=(
                ProductSourceReference(
                    block_id="block-1",
                    source_pointer="/pages/0/blocks/1",
                    physical_page_number=1,
                ),
            ),
            es_document_id=f"product-semantic:{product_id}:1",
            embedding_status=ProductEmbeddingStatus.NOT_DONE,
            embedding_generation=2,
            created_at=NOW,
            updated_at=NOW,
        ),
    )


class FakeEmbeddingClient:
    def __init__(self) -> None:
        self.inputs: tuple[str, ...] = ()

    async def embed_texts(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        self.inputs = texts
        return tuple(VECTOR for _ in texts)


class FakeCategoryRepository:
    def __init__(self, category: CategoryProfile) -> None:
        self.category = category
        self.metadata = ()
        self.writeback: tuple[str, int] | None = None
        self.not_applicable = False
        self.released = False

    async def replace_embedding_metadata(self, category_id, metadata, *, worker_id=None, generation=None):
        self.metadata = metadata
        self.writeback = (worker_id, generation)
        return self.category.model_copy(update={"embedding_status": CategoryEmbeddingStatus.DONE})

    async def mark_embedding_not_applicable(self, category_id, *, worker_id, generation):
        self.not_applicable = True
        return self.category.model_copy(update={"embedding_status": CategoryEmbeddingStatus.DONE})

    async def mark_embedding_failed(self, category_id, *, worker_id=None, generation=None):
        return None

    async def release_embedding_lease(self, category_id, worker_id, generation):
        self.released = True
        return True


class FakeProductRepository:
    def __init__(self) -> None:
        self.ready: list[dict[str, object]] = []
        self.failed: list[dict[str, object]] = []
        self.released: tuple[object, ...] = ()

    async def mark_embedding_ready(self, product_id, **kwargs):
        self.ready.append({"product_id": product_id, **kwargs})
        return None

    async def mark_embedding_failed(self, product_id, **kwargs):
        self.failed.append({"product_id": product_id, **kwargs})
        return None

    async def release_embedding_leases(self, semantic_text_ids, worker_id):
        self.released = semantic_text_ids
        return len(semantic_text_ids)


class FakeVectorIndex:
    def __init__(self) -> None:
        self.category_documents = ()
        self.product_documents = ()
        self.deactivated = False
        self.product_results: tuple[VectorWriteResult, ...] | None = None

    async def upsert_category_documents(self, documents):
        self.category_documents = documents
        return tuple(VectorWriteResult(document_id=item.document_id, succeeded=True) for item in documents)

    async def deactivate_category_documents(self, category):
        self.deactivated = True
        return tuple(
            VectorWriteResult(
                document_id=f"category-vector:{category.id}:{vector_type.value}",
                succeeded=True,
            )
            for vector_type in CategoryVectorType
        )

    async def upsert_product_documents(self, documents):
        self.product_documents = documents
        if self.product_results is not None:
            return self.product_results
        return tuple(VectorWriteResult(document_id=item.document_id, succeeded=True) for item in documents)


@pytest.mark.asyncio
async def test_category_handler_embeds_and_stores_complete_original_sources() -> None:
    category = _category()
    claimed_sources = tuple(
        item.model_copy(
            update={
                "content": "1.数据库特征：只能使用领取时读取的当前内容。"
            }
        )
        if item.vector_type is CategoryVectorType.用途
        else item
        for item in _category_sources(category)
    )
    repository = FakeCategoryRepository(category)
    embedding = FakeEmbeddingClient()
    index = FakeVectorIndex()
    handler = SyncCategoryEmbeddingHandler(repository, embedding, index)

    result = await handler.execute(
        CategoryEmbeddingWorkItem(
            category=category,
            sources=claimed_sources,
        ),
        "worker-1",
    )

    expected_sources = {
        item.vector_type: item.content for item in claimed_sources
    }
    assert result is EmbeddingSyncOutcome.COMPLETED
    assert embedding.inputs == tuple(expected_sources[item] for item in CategoryVectorType)
    assert {item.vector_type: item.source_text for item in index.category_documents} == expected_sources
    assert repository.writeback == ("worker-1", category.embedding_generation)
    assert len(repository.metadata) == len(CategoryVectorType)


def test_done_category_work_item_rejects_incomplete_feature_sources() -> None:
    category = _category()

    with pytest.raises(ValidationError, match="complete"):
        CategoryEmbeddingWorkItem(
            category=category,
            sources=_category_sources(category)[:-1],
        )


@pytest.mark.asyncio
async def test_inactive_category_is_deactivated_without_calling_embedding() -> None:
    category = _category(CategoryStatus.NOT_DONE)
    repository = FakeCategoryRepository(category)
    embedding = FakeEmbeddingClient()
    index = FakeVectorIndex()

    result = await SyncCategoryEmbeddingHandler(repository, embedding, index).execute(
        CategoryEmbeddingWorkItem(category=category),
        "worker-1",
    )

    assert result is EmbeddingSyncOutcome.NOT_APPLICABLE
    assert embedding.inputs == ()
    assert index.deactivated is True
    assert repository.not_applicable is True


@pytest.mark.asyncio
async def test_product_handler_preserves_text_and_marks_partial_result_per_row() -> None:
    first = _product_work_item()
    second = _product_work_item()
    repository = FakeProductRepository()
    embedding = FakeEmbeddingClient()
    index = FakeVectorIndex()
    index.product_results = (
        VectorWriteResult(document_id=first.semantic_text.es_document_id, succeeded=True),
        VectorWriteResult(
            document_id=second.semantic_text.es_document_id,
            succeeded=False,
            retryable=True,
            error_code="ELASTICSEARCH_429",
        ),
    )

    results = await SyncProductEmbeddingBatchHandler(repository, embedding, index).execute(
        (first, second),
        "worker-1",
    )

    assert results == (
        EmbeddingSyncOutcome.COMPLETED,
        EmbeddingSyncOutcome.RETRYABLE_FAILURE,
    )
    assert embedding.inputs == (
        first.semantic_text.semantic_text,
        second.semantic_text.semantic_text,
    )
    assert index.product_documents[0].semantic_text == first.semantic_text.semantic_text
    assert index.product_documents[0].category_id is None
    assert repository.ready[0]["generation"] == first.semantic_text.embedding_generation
    assert repository.released == (second.semantic_text.id,)
