from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.domain.product_profile import ProductProfileStatus
from app.infrastructure.tasks import product_profile_worker as worker_module


NOW = datetime(2026, 8, 11, tzinfo=UTC)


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


class FakeRepository:
    def __init__(self, work_item: object | None) -> None:
        self.work_item = work_item

    async def claim_next(self, worker_id, lease_until):
        claimed = self.work_item
        self.work_item = None
        return claimed

    async def renew_lease(self, *args):
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "handler_name"),
    (
        (ProductProfileStatus.DIRTY, "GenerateProductProfileHandler"),
        (ProductProfileStatus.VECTOR_DIRTY, "SyncProductProfileEmbeddingHandler"),
    ),
)
async def test_profile_worker_dispatches_claim_by_state(
    monkeypatch,
    status: ProductProfileStatus,
    handler_name: str,
) -> None:
    work_item = SimpleNamespace(
        profile=SimpleNamespace(id=uuid4(), generation=2, status=status)
    )
    repository = FakeRepository(work_item)
    calls: list[tuple[object, str]] = []

    class FakeHandler:
        def __init__(self, *args, **kwargs):
            pass

        async def execute(self, claimed, worker_id):
            calls.append((claimed, worker_id))

    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyProductProfileRepository",
        lambda session: repository,
    )
    monkeypatch.setattr(worker_module, handler_name, FakeHandler)
    vector_index = FakeVectorIndex()
    worker = worker_module.ProductProfileWorker(
        session_factory=FakeSessionFactory(),
        embedding_client=object(),
        vector_index=vector_index,
        reranker=object(),
        extractor=object(),
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=30,
        worker_id="profile-worker-test",
        now=lambda: NOW,
    )

    assert await worker.run_once() is True
    assert vector_index.ensure_count == 1
    assert calls == [(work_item, "profile-worker-test")]
