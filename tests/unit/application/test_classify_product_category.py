from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.agents.product_category_classification_output_schemas import ProductCategoryDisambiguationOutput
from app.application.classify_product_category import ClassifyProductCategoryHandler
from app.domain.category_profile import BoundaryStatus, CategoryBoundary
from app.domain.product_category_classification import (
    CategoryAspectSimilarity,
    ProductCategoryClassificationAnalysis,
    ProductCategoryClassificationStatus,
    ProductCategoryClassificationWorkItem,
    ProductCategoryDecision,
    ProductCategoryDecisionSource,
    ProductCategoryHumanReviewReason,
    ProductCategoryProjectionStatus,
)
from app.domain.product_profile import ProductProfileAspect, ProductSemanticCandidate, RerankResult


NOW = datetime(2026, 8, 20, tzinfo=UTC)
CATEGORY_IDS = tuple(UUID(int=index) for index in range(1, 8))


def _analysis() -> ProductCategoryClassificationAnalysis:
    return ProductCategoryClassificationAnalysis(
        id=UUID(int=100), product_id=UUID(int=101),
        status=ProductCategoryClassificationStatus.RUNNING,
        version=2, run_count=0, attempt_count=1,
        projection_status=ProductCategoryProjectionStatus.NOT_DONE,
        created_at=NOW, updated_at=NOW,
    )


def _work_item(*, boundary: bool = False, has_content: bool = True) -> ProductCategoryClassificationWorkItem:
    boundaries = ()
    if boundary:
        boundaries = (
            CategoryBoundary(
                id=UUID(int=200), category_a_id=CATEGORY_IDS[0], category_b_id=CATEGORY_IDS[1],
                category_a_features=("特征 A",), category_b_features=("特征 B",),
                status=BoundaryStatus.DONE, created_at=NOW, updated_at=NOW,
            ),
        )
    profile = SimpleNamespace(
        product=SimpleNamespace(name="测试产品", model="M1"),
        features=tuple(SimpleNamespace(has_content=has_content) for _ in ProductProfileAspect),
    )
    return ProductCategoryClassificationWorkItem.model_construct(
        analysis=_analysis(), product_profile=profile, semantic_texts=(),
        product_profile_embeddings=(), category_vectors=(), boundaries=boundaries,
        product_profile_fingerprint="a" * 64, taxonomy_fingerprint="b" * 64,
        claimed_at=NOW,
    )


class FakeRepository:
    def __init__(self) -> None:
        self.saved = None
        self.review_reason = None
        self.failed = None

    async def save_machine_run(self, work_item, worker_id, data):
        self.saved = data
        return work_item.analysis

    async def require_human_review(self, work_item, worker_id, reason):
        self.review_reason = reason
        return work_item.analysis

    async def mark_failed(self, work_item, worker_id, *, stage, error_code):
        self.failed = (stage, error_code)
        return work_item.analysis


class FakeCategoryRetriever:
    def __init__(self, top: Decimal, second: Decimal) -> None:
        self.top = top
        self.second = second

    async def load_product_profile_vectors(self, **kwargs):
        return {aspect: (0.1,) for aspect in ProductProfileAspect}

    async def retrieve_category_similarities(self, **kwargs):
        return tuple(
            CategoryAspectSimilarity(
                category_id=category_id, category_name=f"类别{index + 1}", aspect=aspect,
                cosine_similarity=self.top if index == 0 else self.second if index == 1 else Decimal("0.10"),
            )
            for index, category_id in enumerate(CATEGORY_IDS)
            for aspect in ProductProfileAspect
        )


class FakeEmbedding:
    async def embed_texts(self, texts):
        return ((0.1,),)


class FakeSemanticRetriever:
    async def hybrid_retrieve(self, **kwargs):
        return (
            ProductSemanticCandidate(
                document_id="product-semantic:101:1", sequence_no=1,
                semantic_text="产品原文证据", source_hash="c" * 64, generation=1,
                bm25_score=1.0, vector_similarity=0.8,
            ),
        )


class FakeReranker:
    model_name = "rerank-test"

    async def rerank(self, **kwargs):
        return (RerankResult(index=0, score=0.9),)


class FakeDisambiguator:
    model_name = "deepseek-test"

    def __init__(self, decision: str) -> None:
        self.decision = decision
        self.call = None

    async def disambiguate(self, **kwargs):
        self.call = kwargs
        return ProductCategoryDisambiguationOutput(
            decision=self.decision,
            evidence_document_ids=[kwargs["candidates"][0].document_id],
        )


def _handler(repository, retriever, disambiguator):
    return ClassifyProductCategoryHandler(
        repository=repository, category_retriever=retriever,
        semantic_retriever=FakeSemanticRetriever(), embedding_client=FakeEmbedding(),
        reranker=FakeReranker(), disambiguator=disambiguator,
    )


@pytest.mark.asyncio
async def test_direct_large_gap_assigns_top_one_without_llm() -> None:
    repository = FakeRepository()
    disambiguator = FakeDisambiguator("类别1")
    result = await _handler(repository, FakeCategoryRetriever(Decimal("0.80"), Decimal("0.70")), disambiguator).handle(_work_item(), worker_id="worker")
    assert result.id == UUID(int=100)
    assert repository.saved.machine_decision is ProductCategoryDecision.CATEGORY
    assert repository.saved.machine_category_id == CATEGORY_IDS[0]
    assert repository.saved.decision_source is ProductCategoryDecisionSource.KNN_TOP1
    assert disambiguator.call is None


@pytest.mark.asyncio
async def test_close_scores_use_oriented_boundary_rag_and_llm() -> None:
    repository = FakeRepository()
    disambiguator = FakeDisambiguator("类别2")
    await _handler(repository, FakeCategoryRetriever(Decimal("0.80"), Decimal("0.77")), disambiguator).handle(_work_item(boundary=True), worker_id="worker")
    assert disambiguator.call["category_a_name"] == "类别1"
    assert disambiguator.call["category_a_features"] == ("特征 A",)
    assert repository.saved.machine_category_id == CATEGORY_IDS[1]
    assert repository.saved.rag_evidence[0].document_id == "product-semantic:101:1"
    assert repository.saved.decision_source is ProductCategoryDecisionSource.BOUNDARY_LLM


@pytest.mark.asyncio
async def test_missing_profile_content_routes_directly_to_human() -> None:
    repository = FakeRepository()
    await _handler(repository, FakeCategoryRetriever(Decimal("0.80"), Decimal("0.70")), FakeDisambiguator("类别1")).handle(_work_item(has_content=False), worker_id="worker")
    assert repository.review_reason is ProductCategoryHumanReviewReason.INCOMPLETE_PRODUCT_PROFILE
    assert repository.saved is None
