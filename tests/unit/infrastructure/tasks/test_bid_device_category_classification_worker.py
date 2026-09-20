from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.category_profile import CategorySemanticAspect
from app.infrastructure.tasks import bid_device_category_classification_worker as worker_module
from app.infrastructure.tasks.bid_device_category_classification_worker import (
    BidDeviceCategoryClassificationWorker,
)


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


class FakeVectorIndex:
    def __init__(self):
        self.ensure_count = 0

    async def ensure_indices(self):
        self.ensure_count += 1


class NamedDependency:
    model_name = "test"


def _worker(vector_index):
    return BidDeviceCategoryClassificationWorker(
        session_factory=FakeSessionFactory(),
        category_retriever=vector_index,
        embedding_client=NamedDependency(),
        semantic_mapper=NamedDependency(),
        disambiguator=NamedDependency(),
        weights={aspect: Decimal("0.20") for aspect in CategorySemanticAspect},
        score_threshold=Decimal("0.60"),
        ambiguity_margin=Decimal("0.05"),
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=10,
        worker_id="worker-test",
        now=lambda: datetime(2026, 9, 3, tzinfo=UTC),
    )


@pytest.mark.asyncio
async def test_worker_initializes_indices_once_and_returns_false_without_task(
    monkeypatch,
) -> None:
    FakeRepository.claims = 0
    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyBidDeviceCategoryClassificationRepository",
        FakeRepository,
    )
    vector_index = FakeVectorIndex()
    worker = _worker(vector_index)

    assert await worker.run_once() is False
    assert await worker.run_once() is False
    assert vector_index.ensure_count == 1
    assert FakeRepository.claims == 2


def test_worker_rejects_heartbeat_not_shorter_than_lease() -> None:
    with pytest.raises(ValueError, match="lease"):
        BidDeviceCategoryClassificationWorker(
            session_factory=FakeSessionFactory(),
            category_retriever=FakeVectorIndex(),
            embedding_client=NamedDependency(),
            semantic_mapper=NamedDependency(),
            disambiguator=NamedDependency(),
            weights={aspect: Decimal("0.20") for aspect in CategorySemanticAspect},
            score_threshold=Decimal("0.60"),
            ambiguity_margin=Decimal("0.05"),
            poll_interval_seconds=0,
            lease_seconds=30,
            heartbeat_seconds=30,
        )

