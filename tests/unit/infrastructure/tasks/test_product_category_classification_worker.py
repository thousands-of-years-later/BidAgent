from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.product_profile import ProductProfileAspect
from app.infrastructure.tasks import product_category_classification_worker as worker_module
from app.infrastructure.tasks.product_category_classification_worker import ProductCategoryClassificationWorker


class FakeSessionContext:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc, traceback):
        return False


class FakeSessionFactory:
    def __call__(self):
        return FakeSessionContext()


class FakeRepository:
    claims = 0

    def __init__(self, session):
        pass

    async def claim_next(self, worker_id, lease_until):
        type(self).claims += 1
        return None

    async def claim_pending_projection(self):
        return None


class FakeVectorIndex:
    def __init__(self):
        self.ensure_count = 0

    async def ensure_indices(self):
        self.ensure_count += 1


class NamedDependency:
    model_name = "test"


def _worker(vector_index):
    return ProductCategoryClassificationWorker(
        session_factory=FakeSessionFactory(), category_retriever=vector_index,
        semantic_retriever=vector_index, embedding_client=NamedDependency(),
        reranker=NamedDependency(), disambiguator=NamedDependency(),
        weights={aspect: Decimal("0.20") for aspect in ProductProfileAspect},
        score_threshold=Decimal("0.60"), ambiguity_margin=Decimal("0.05"),
        retrieval_top_k=10, rerank_top_n=5, vector_min_similarity=0.30,
        rerank_min_score=0.20, poll_interval_seconds=0, lease_seconds=60,
        heartbeat_seconds=10, worker_id="worker-test",
        now=lambda: datetime(2026, 8, 20, tzinfo=UTC),
    )


@pytest.mark.asyncio
async def test_worker_initializes_indices_once_and_returns_false_without_ready_task(monkeypatch) -> None:
    FakeRepository.claims = 0
    monkeypatch.setattr(worker_module, "SqlAlchemyProductCategoryClassificationRepository", FakeRepository)
    vector_index = FakeVectorIndex()
    worker = _worker(vector_index)
    assert await worker.run_once() is False
    assert await worker.run_once() is False
    assert vector_index.ensure_count == 1
    assert FakeRepository.claims == 2


def test_worker_rejects_heartbeat_not_shorter_than_lease() -> None:
    with pytest.raises(ValueError, match="lease"):
        ProductCategoryClassificationWorker(
            session_factory=FakeSessionFactory(), category_retriever=FakeVectorIndex(),
            semantic_retriever=FakeVectorIndex(), embedding_client=NamedDependency(),
            reranker=NamedDependency(), disambiguator=NamedDependency(), weights={},
            score_threshold=Decimal("0.60"), ambiguity_margin=Decimal("0.05"),
            retrieval_top_k=10, rerank_top_n=5, vector_min_similarity=0.30,
            rerank_min_score=0.20, poll_interval_seconds=0, lease_seconds=30,
            heartbeat_seconds=30,
        )
