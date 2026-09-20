from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.application.extract_bid_device_library import BidDeviceLibraryExecutionError
from app.domain.bid_document import BidDocumentType
from app.domain.bid_device_library import (
    BidDeviceLibraryExtraction,
    BidDeviceLibraryFailureStage,
    BidDeviceLibraryStatus,
)
from app.infrastructure.tasks import bid_device_library_worker as worker_module
from app.shared.config import Settings


NOW = datetime(2026, 8, 22, tzinfo=UTC)
BASE_SETTINGS = {
    "DATABASE_URL": "postgresql+asyncpg://user:password@localhost/bid_agent",
    "MINIO_ENDPOINT": "localhost:9000",
    "MINIO_ACCESS_KEY": "test-access-key",
    "MINIO_SECRET_KEY": "test-secret-key",
}


def _extraction() -> BidDeviceLibraryExtraction:
    return BidDeviceLibraryExtraction(
        id=uuid4(),
        document_id=uuid4(),
        status=BidDeviceLibraryStatus.EXTRACTING,
        version=2,
        generation=3,
        attempt_count=1,
        lease_owner="worker-test",
        lease_until=NOW,
        created_at=NOW,
        updated_at=NOW,
    )


class _SessionContext:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *args):
        return None


class _SessionFactory:
    def __call__(self):
        return _SessionContext()


class _Repository:
    def __init__(self) -> None:
        self.item = _extraction()
        self.claimed = False
        self.failure = None
        self.claimed_document_types = []

    async def claim_next(self, worker_id, lease_until, document_type):
        self.claimed_document_types.append(document_type)
        if self.claimed:
            return None
        self.claimed = True
        return self.item

    async def renew_lease(self, *args):
        return True

    async def mark_failed(self, extraction_id, worker_id, generation, stage, error_code):
        self.failure = (extraction_id, worker_id, generation, stage, error_code)


def test_worker_build_reports_text_and_visual_configuration_together() -> None:
    settings = Settings(_env_file=None, **BASE_SETTINGS)

    with pytest.raises(RuntimeError) as captured:
        worker_module.build_bid_device_library_worker(settings)

    message = str(captured.value)
    assert "DEEPSEEK_API_KEY" in message
    assert "VISION_BASE_URL" in message
    assert "VISION_API_KEY" in message
    assert "VISION_MODEL" in message


@pytest.mark.asyncio
async def test_worker_passes_owner_and_generation_to_handler(monkeypatch) -> None:
    repository = _Repository()
    executed = []
    vision = object()
    preparer = object()
    injected_vision = []
    injected_preparers = []
    injected_fact_limits = []

    class _Handler:
        def __init__(self, **kwargs):
            injected_vision.append(kwargs["vision"])
            injected_preparers.append(kwargs["visual_image_preparer"])
            injected_fact_limits.append(kwargs["fact_batch_max_fields"])

        async def execute(self, extraction_id, *, worker_id, generation):
            executed.append((extraction_id, worker_id, generation))

    monkeypatch.setattr(worker_module, "SqlAlchemyBidDeviceLibraryRepository", lambda session: repository)
    monkeypatch.setattr(worker_module, "RunBidDeviceLibraryExtractionHandler", _Handler)
    worker = worker_module.BidDeviceLibraryWorker(
        session_factory=_SessionFactory(),
        artifact_reader=object(),
        typography_extractor=object(),
        llm=object(),
        vision=vision,
        visual_image_preparer=preparer,
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=30,
        fact_batch_max_fields=17,
        worker_id="worker-test",
        now=lambda: NOW,
    )

    assert await worker.run_once() is True
    assert executed == [(repository.item.id, "worker-test", 3)]
    assert injected_vision == [vision]
    assert injected_preparers == [preparer]
    assert injected_fact_limits == [17]
    assert repository.claimed_document_types == [BidDocumentType.TENDER_DOCUMENT]


def test_worker_rejects_non_positive_fact_batch_limit() -> None:
    with pytest.raises(ValueError, match="fact batch field limit must be positive"):
        worker_module.BidDeviceLibraryWorker(
            session_factory=_SessionFactory(),
            artifact_reader=object(),
            typography_extractor=object(),
            llm=object(),
            vision=object(),
            poll_interval_seconds=0,
            lease_seconds=60,
            heartbeat_seconds=30,
            fact_batch_max_fields=0,
        )


@pytest.mark.asyncio
async def test_worker_persists_only_sanitized_technical_failure(monkeypatch) -> None:
    repository = _Repository()

    class _Handler:
        def __init__(self, **kwargs):
            pass

        async def execute(self, *args, **kwargs):
            raise BidDeviceLibraryExecutionError(
                BidDeviceLibraryFailureStage.ARTIFACT,
                "DOCUMENT_IR_LOAD_FAILED",
            )

    monkeypatch.setattr(worker_module, "SqlAlchemyBidDeviceLibraryRepository", lambda session: repository)
    monkeypatch.setattr(worker_module, "RunBidDeviceLibraryExtractionHandler", _Handler)
    worker = worker_module.BidDeviceLibraryWorker(
        session_factory=_SessionFactory(),
        artifact_reader=object(),
        typography_extractor=object(),
        llm=object(),
        vision=object(),
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=30,
        worker_id="worker-test",
        now=lambda: NOW,
    )

    assert await worker.run_once() is True
    assert repository.failure == (
        repository.item.id,
        "worker-test",
        3,
        BidDeviceLibraryFailureStage.ARTIFACT,
        "DOCUMENT_IR_LOAD_FAILED",
    )
