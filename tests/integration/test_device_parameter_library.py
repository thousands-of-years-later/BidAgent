from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.application.ports.bid_device_library_repository import TenderDeviceBundle
from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.bid_document import BidDocumentType
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceFactKind,
    BidDeviceFactStatus,
    BidDeviceLibraryStatus,
    TenderDevice,
    TenderDeviceFact,
    TenderSourceReference,
)
from app.domain.document_ir import DocumentIR
from app.infrastructure.db.models.bid_device_library import (
    BidDeviceLibraryExtractionModel,
)
from app.infrastructure.db.models.bid_document import BidDocumentModel
from app.infrastructure.db.repositories.bid_device_library_repository import (
    SqlAlchemyBidDeviceLibraryRepository,
)
from app.shared.config import get_settings


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
pytestmark = pytest.mark.integration


def _integration_tests_enabled() -> bool:
    return os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) == "1"


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated PostgreSQL.",
)
def test_parameter_task_claim_parse_audit_and_atomic_fact_persistence() -> None:
    asyncio.run(_scenario())


async def _scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    document_id = uuid4()
    extraction_id = None
    now = datetime.now(UTC)
    try:
        async with sessions() as session:
            session.add(
                BidDocumentModel(
                    id=document_id,
                    file_name=f"device-parameter-{document_id}.pdf",
                    file_format="PDF",
                    file_hash=uuid4().hex * 2,
                    version=1,
                    upload_date=now,
                    page_count=None,
                    object_key=f"test/{document_id}.pdf",
                    document_type=BidDocumentType.DEVICE_PARAMETER_DOCUMENT.value,
                )
            )
            await session.commit()

        async with sessions() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session, now=lambda: now)
            created = await repository.create_or_get(
                document_id,
                BidDocumentType.DEVICE_PARAMETER_DOCUMENT,
            )
            assert created.status is BidDeviceLibraryStatus.QUEUED
            extraction_id = created.id

        async with sessions() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session, now=lambda: now)
            claimed = await repository.claim_next(
                "parameter-worker-integration",
                now + timedelta(minutes=10),
                BidDocumentType.DEVICE_PARAMETER_DOCUMENT,
            )
            assert claimed is not None
            assert claimed.id == extraction_id
            parsed = ParsedDocumentArtifacts(
                document_ir=DocumentIR(
                    schema_version="2.0",
                    document_id=str(document_id),
                    parser_name="integration",
                    parser_version="1",
                    parser_backend="test",
                    pages=(),
                ),
                middle_json_object_key="test/middle.json",
                content_list_object_key="test/content_list.json",
                document_ir_object_key="test/document_ir-v2.0.json",
            )
            saved = await repository.save_parse_artifacts(
                claimed.id,
                "parameter-worker-integration",
                claimed.generation,
                parsed,
            )
            assert saved.document_ir_object_key == "test/document_ir-v2.0.json"

        source = TenderSourceReference(
            block_id="title-1",
            source_pointer="/title-1",
            physical_page_number=1,
        )
        device_id = uuid4()
        bundle = TenderDeviceBundle(
            device=TenderDevice(
                id=device_id,
                extraction_id=extraction_id,
                name="监护仪",
                sequence_no=1,
                source_refs=(source,),
                fact_count=1,
            ),
            facts=(
                TenderDeviceFact(
                    id=uuid4(),
                    device_id=device_id,
                    sequence_no=1,
                    kind=BidDeviceFactKind.KEY_VALUE,
                    key_text="用途",
                    value_text="临床监护",
                    fact_status=BidDeviceFactStatus.CONFIRMED,
                    extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
                    source_refs=(source,),
                ),
            ),
        )
        async with sessions() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session, now=lambda: now)
            completed = await repository.finalize(
                extraction_id,
                "parameter-worker-integration",
                claimed.generation,
                status=BidDeviceLibraryStatus.COMPLETED,
                extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
                model_name="integration-model",
                vision_model_name=None,
                prompt_versions={"device_parameter_titles": "1.0"},
                review_issues=(),
                devices=(bundle,),
            )
            assert completed.status is BidDeviceLibraryStatus.COMPLETED
            total, devices = await repository.list_devices(extraction_id, 0, 10)
            fact_total, facts = await repository.list_facts(
                extraction_id,
                devices[0].id,
                0,
                10,
            )
            assert total == fact_total == 1
            assert facts[0].value_text == "临床监护"
    finally:
        async with sessions() as session:
            await session.execute(
                delete(BidDeviceLibraryExtractionModel).where(
                    BidDeviceLibraryExtractionModel.document_id == document_id
                )
            )
            await session.execute(
                delete(BidDocumentModel).where(BidDocumentModel.id == document_id)
            )
            await session.commit()
        await engine.dispose()
