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
from app.infrastructure.tasks import device_parameter_library_worker as worker_module
from app.shared.config import Settings


NOW = datetime(2026, 8, 24, tzinfo=UTC)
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
        lease_owner="parameter-worker-test",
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
        self.claimed_document_types = []
        self.failure = None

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


def test_worker_build_requires_text_and_mineru_but_not_vision_configuration() -> None:
    settings = Settings(_env_file=None, **BASE_SETTINGS)

    with pytest.raises(RuntimeError) as captured:
        worker_module.build_device_parameter_library_worker(settings)

    message = str(captured.value)
    assert "DEEPSEEK_API_KEY" in message
    assert "MINERU_API_TOKEN" in message
    assert "VISION_" not in message


@pytest.mark.asyncio
async def test_worker_claims_only_parameter_documents_and_passes_fence(monkeypatch) -> None:
    repository = _Repository()
    executed = []
    injected_fact_limits = []

    class _Handler:
        def __init__(self, **kwargs):
            injected_fact_limits.append(kwargs["fact_batch_max_fields"])

        async def execute(self, extraction_id, *, worker_id, generation):
            executed.append((extraction_id, worker_id, generation))

    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyBidDeviceLibraryRepository",
        lambda session: repository,
    )
    monkeypatch.setattr(
        worker_module,
        "RunDeviceParameterLibraryExtractionHandler",
        _Handler,
    )
    worker = worker_module.DeviceParameterLibraryWorker(
        session_factory=_SessionFactory(),
        parser=object(),
        artifact_reader=object(),
        llm=object(),
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=30,
        fact_batch_max_fields=19,
        worker_id="parameter-worker-test",
        now=lambda: NOW,
    )

    assert await worker.run_once() is True
    assert executed == [(repository.item.id, "parameter-worker-test", 3)]
    assert injected_fact_limits == [19]
    assert repository.claimed_document_types == [
        BidDocumentType.DEVICE_PARAMETER_DOCUMENT
    ]


def test_worker_rejects_non_positive_fact_batch_limit() -> None:
    with pytest.raises(ValueError, match="fact batch field limit must be positive"):
        worker_module.DeviceParameterLibraryWorker(
            session_factory=_SessionFactory(),
            parser=object(),
            artifact_reader=object(),
            llm=object(),
            poll_interval_seconds=0,
            lease_seconds=60,
            heartbeat_seconds=30,
            fact_batch_max_fields=-1,
        )


@pytest.mark.asyncio
async def test_worker_saves_sanitized_parser_failure(monkeypatch) -> None:
    repository = _Repository()

    class _Handler:
        def __init__(self, **kwargs):
            pass

        async def execute(self, *args, **kwargs):
            raise BidDeviceLibraryExecutionError(
                BidDeviceLibraryFailureStage.PARSER,
                "MinerUContractError",
            )

    monkeypatch.setattr(
        worker_module,
        "SqlAlchemyBidDeviceLibraryRepository",
        lambda session: repository,
    )
    monkeypatch.setattr(
        worker_module,
        "RunDeviceParameterLibraryExtractionHandler",
        _Handler,
    )
    worker = worker_module.DeviceParameterLibraryWorker(
        session_factory=_SessionFactory(),
        parser=object(),
        artifact_reader=object(),
        llm=object(),
        poll_interval_seconds=0,
        lease_seconds=60,
        heartbeat_seconds=30,
        worker_id="parameter-worker-test",
        now=lambda: NOW,
    )

    assert await worker.run_once() is True
    assert repository.failure == (
        repository.item.id,
        "parameter-worker-test",
        3,
        BidDeviceLibraryFailureStage.PARSER,
        "MinerUContractError",
    )
