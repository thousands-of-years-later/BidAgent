from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.application.sync_embeddings import EmbeddingSyncOutcome
from app.domain.vector_index import CategoryEmbeddingWorkItem
from app.infrastructure.tasks import embedding_worker as worker_module


NOW = datetime(2026, 8, 10, tzinfo=UTC)


class FakeSessionContext:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeSessionFactory:
    def __call__(self) -> FakeSessionContext:
        return FakeSessionContext()


class FakeVectorIndex:
    def __init__(self) -> None:
        self.ensure_count = 0

    async def ensure_indices(self) -> None:
        self.ensure_count += 1


class FakeCategoryRepository:
    def __init__(self, claimed: object | None) -> None:
        self.claimed = claimed

    async def claim_next_embedding(self, worker_id, lease_until):
        claimed = self.claimed
        self.claimed = None
        return claimed

    async def renew_embedding_lease(self, *args: object) -> bool:
        return True


class FakeProductRepository:
    async def claim_embedding_batch(self, *args: object, **kwargs: object):
        return ()

    async def renew_embedding_leases(self, *args: object) -> int:
        return 0


@pytest.mark.asyncio
async def test_worker_initializes_indices_and_processes_claimed_category(monkeypatch) -> None:
    claimed = CategoryEmbeddingWorkItem.model_construct(
        category=SimpleNamespace(id=uuid4(), embedding_generation=1)
    )
    category_repository = FakeCategoryRepository(claimed)
    product_repository = FakeProductRepository()
    executed: list[tuple[object, str]] = []

    class FakeHandler:
        def __init__(self, *args: object) -> None:
            pass

        async def execute(self, work_item: object, worker_id: str):
            executed.append((work_item, worker_id))
            return EmbeddingSyncOutcome.COMPLETED

    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyCategoryProfileRepository",
        lambda session: category_repository,
    )
    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyProductRepository",
        lambda session: product_repository,
    )
    monkeypatch.setattr(worker_module, "SyncCategoryEmbeddingHandler", FakeHandler)
    vector_index = FakeVectorIndex()
    worker = worker_module.EmbeddingWorker(
        session_factory=FakeSessionFactory(),
        embedding_client=object(),
        vector_index=vector_index,
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=30,
        batch_size=10,
        worker_id="embedding-worker-test",
        now=lambda: NOW,
    )

    assert await worker.run_once() is True
    assert vector_index.ensure_count == 1
    assert executed == [(claimed, "embedding-worker-test")]


@pytest.mark.asyncio
async def test_worker_returns_false_when_no_dirty_work(monkeypatch) -> None:
    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyCategoryProfileRepository",
        lambda session: FakeCategoryRepository(None),
    )
    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyProductRepository",
        lambda session: FakeProductRepository(),
    )
    vector_index = FakeVectorIndex()
    worker = worker_module.EmbeddingWorker(
        session_factory=FakeSessionFactory(),
        embedding_client=object(),
        vector_index=vector_index,
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=30,
        batch_size=10,
        worker_id="embedding-worker-test",
        now=lambda: NOW,
    )

    assert await worker.run_once() is False
    assert vector_index.ensure_count == 1
