from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.application.classify_bid_document_section import (
    BidDocumentSectionExecutionError,
)
from app.domain.bid_document_section import (
    BidDocumentSectionAnalysis,
    BidDocumentSectionAnalysisStatus,
    BidDocumentSectionFailureStage,
)
from app.infrastructure.tasks import bid_document_section_worker as worker_module


NOW = datetime(2026, 8, 21, tzinfo=UTC)


def _analysis() -> BidDocumentSectionAnalysis:
    return BidDocumentSectionAnalysis(
        id=uuid4(),
        document_id=uuid4(),
        status=BidDocumentSectionAnalysisStatus.QUEUED,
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
    def __init__(self) -> None:
        self.analysis = _analysis()
        self.claimed = False
        self.failure: tuple[BidDocumentSectionFailureStage, str] | None = None

    async def claim_next(self, worker_id: str, lease_until: datetime):
        if self.claimed:
            return None
        self.claimed = True
        return self.analysis

    async def mark_failed(self, analysis_id, stage, error_code) -> None:
        self.failure = (stage, error_code)

    async def renew_lease(self, *args: object) -> bool:
        return True


@pytest.mark.asyncio
async def test_worker_runs_claimed_analysis(monkeypatch: pytest.MonkeyPatch) -> None:
    repository = FakeRepository()
    executed: list[object] = []
    fallback = object()
    received_fallbacks: list[object] = []

    class FakeHandler:
        def __init__(self, *args: object, **kwargs: object) -> None:
            received_fallbacks.append(kwargs["docx_directory_fallback"])

        async def execute(self, analysis_id: object) -> None:
            executed.append(analysis_id)

    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyBidDocumentSectionAnalysisRepository",
        lambda session: repository,
    )
    monkeypatch.setattr(
        worker_module,
        "RunBidDocumentSectionAnalysisHandler",
        FakeHandler,
    )
    worker = worker_module.BidDocumentSectionWorker(
        session_factory=FakeSessionFactory(),
        parser=object(),
        selector=object(),
        docx_directory_fallback=fallback,
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=60,
        now=lambda: NOW,
    )

    assert await worker.run_once() is True
    assert executed == [repository.analysis.id]
    assert received_fallbacks == [fallback]
    assert repository.failure is None


@pytest.mark.asyncio
async def test_worker_persists_only_sanitized_stage_and_error_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = FakeRepository()

    class FailingHandler:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def execute(self, analysis_id: object) -> None:
            raise BidDocumentSectionExecutionError(
                BidDocumentSectionFailureStage.LLM,
                "TimeoutError",
            )

    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyBidDocumentSectionAnalysisRepository",
        lambda session: repository,
    )
    monkeypatch.setattr(
        worker_module,
        "RunBidDocumentSectionAnalysisHandler",
        FailingHandler,
    )
    worker = worker_module.BidDocumentSectionWorker(
        session_factory=FakeSessionFactory(),
        parser=object(),
        selector=object(),
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=60,
        now=lambda: NOW,
    )

    assert await worker.run_once() is True
    assert repository.failure == (
        BidDocumentSectionFailureStage.LLM,
        "TimeoutError",
    )
