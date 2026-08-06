from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.product_model_scope import (
    ProductModelScopeAnalysis,
    ProductModelScopeAnalysisStatus,
)
from app.infrastructure.tasks import product_model_scope_worker as worker_module


NOW = datetime(2026, 8, 6, tzinfo=UTC)


def _analysis() -> ProductModelScopeAnalysis:
    return ProductModelScopeAnalysis(
        id=uuid4(),
        product_scope_analysis_id=uuid4(),
        status=ProductModelScopeAnalysisStatus.ANALYZING,
        models=("M1", "M2"),
        version=2,
        attempt_count=1,
        created_at=NOW,
        updated_at=NOW,
    )


class FakeSessionContext:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeSessionFactory:
    def __call__(self) -> FakeSessionContext:
        return FakeSessionContext()


class FakeRepository:
    def __init__(self, analysis: ProductModelScopeAnalysis) -> None:
        self.analysis = analysis
        self.claimed = False
        self.failed_error_code: str | None = None

    async def claim_next(self, worker_id: str, lease_until: datetime) -> ProductModelScopeAnalysis | None:
        if self.claimed:
            return None
        self.claimed = True
        return self.analysis

    async def mark_failed(self, analysis_id: object, error_code: str) -> None:
        self.failed_error_code = error_code

    async def renew_lease(self, *args: object) -> bool:
        return True


@pytest.mark.asyncio
async def test_worker_runs_claimed_model_scope_task(monkeypatch: pytest.MonkeyPatch) -> None:
    repository = FakeRepository(_analysis())
    executed: list[object] = []

    class FakeHandler:
        def __init__(self, *args: object) -> None:
            pass

        async def execute(self, analysis_id: object) -> None:
            executed.append(analysis_id)

    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyProductModelScopeAnalysisRepository",
        lambda session: repository,
    )
    monkeypatch.setattr(worker_module, "RunProductModelScopeAnalysisHandler", FakeHandler)
    worker = worker_module.ProductModelScopeWorker(
        session_factory=FakeSessionFactory(),
        parser=object(),
        analyzer=object(),
        artifact_store=object(),
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=60,
        now=lambda: NOW,
    )

    assert await worker.run_once() is True
    assert executed == [repository.analysis.id]
    assert repository.failed_error_code is None


@pytest.mark.asyncio
async def test_worker_persists_only_failure_type(monkeypatch: pytest.MonkeyPatch) -> None:
    repository = FakeRepository(_analysis())

    class FailingHandler:
        def __init__(self, *args: object) -> None:
            pass

        async def execute(self, analysis_id: object) -> None:
            raise ValueError("原始敏感文档内容")

    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyProductModelScopeAnalysisRepository",
        lambda session: repository,
    )
    monkeypatch.setattr(
        worker_module,
        "RunProductModelScopeAnalysisHandler",
        FailingHandler,
    )
    worker = worker_module.ProductModelScopeWorker(
        session_factory=FakeSessionFactory(),
        parser=object(),
        analyzer=object(),
        artifact_store=object(),
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=60,
        now=lambda: NOW,
    )

    assert await worker.run_once() is True
    assert repository.failed_error_code == "ValueError"
