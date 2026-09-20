from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.application.ports.bid_device_library_repository import TenderDeviceBundle
from app.domain.bid_document import BidDocumentType
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceFactKind,
    BidDeviceFactStatus,
    BidDeviceLibraryFailureStage,
    BidDeviceLibraryStatus,
    TenderDevice,
    TenderDeviceFact,
    TenderSourceReference,
)
from app.domain.bid_device_category_classification import (
    BidDeviceCategoryClassificationStatus,
)
from app.infrastructure.db.models.bid_device_category_classification import (
    BidDeviceCategoryClassificationAnalysisModel,
)
from app.infrastructure.db.models.bid_device_library import (
    BidDeviceLibraryExtractionModel,
)
from app.infrastructure.db.models.bid_document import BidDocumentModel
from app.infrastructure.db.models.bid_document_section import (
    BidDocumentSectionAnalysisModel,
)
from app.infrastructure.db.repositories.bid_device_library_repository import (
    SqlAlchemyBidDeviceLibraryRepository,
)
from app.infrastructure.db.repositories.bid_device_category_classification_repository import (
    SqlAlchemyBidDeviceCategoryClassificationRepository,
)
from app.shared.config import get_settings
from app.shared.exceptions import PersistenceError


pytestmark = pytest.mark.integration


@pytest.mark.skipif(
    os.getenv("RUN_INTEGRATION_TESTS") != "1",
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated PostgreSQL.",
)
def test_claim_generation_stale_write_and_atomic_fact_publish() -> None:
    asyncio.run(_scenario())


async def _scenario() -> None:
    engine = create_async_engine(get_settings().database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC)
    document_id = uuid4()
    section_id = uuid4()
    try:
        async with sessions() as session:
            session.add(
                BidDocumentModel(
                    id=document_id,
                    file_name=f"device-library-{document_id}.pdf",
                    file_format="PDF",
                    file_hash=uuid4().hex * 2,
                    version=1,
                    upload_date=now,
                    page_count=1,
                    object_key=f"test/{document_id}.pdf",
                    document_type="TENDER_DOCUMENT",
                )
            )
            session.add(
                BidDocumentSectionAnalysisModel(
                    id=section_id,
                    document_id=document_id,
                    status="COMPLETED",
                    selected_section_identifier="第三章",
                    candidates=[],
                    page_count=1,
                    document_ir_object_key=f"test/{document_id}.json",
                    version=1,
                    attempt_count=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.commit()

        async with sessions() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session, now=lambda: now)
            created = await repository.create_or_get(
                document_id,
                BidDocumentType.TENDER_DOCUMENT,
            )
            assert created.status is BidDeviceLibraryStatus.WAITING_FOR_SECTION

        async with sessions() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session, now=lambda: now)
            claimed = await repository.claim_next(
                "worker-a",
                now + timedelta(minutes=10),
                BidDocumentType.TENDER_DOCUMENT,
            )
            assert claimed is not None
            assert claimed.generation > created.generation

        source = TenderSourceReference(
            block_id="b1",
            source_pointer="/pages/0/blocks/1",
            line_index=0,
        )
        device_id = uuid4()
        bundle = TenderDeviceBundle(
            device=TenderDevice(
                id=device_id,
                extraction_id=claimed.id,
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
            with pytest.raises(PersistenceError, match="Stale"):
                await repository.finalize(
                    claimed.id,
                    "worker-a",
                    claimed.generation - 1,
                    status=BidDeviceLibraryStatus.COMPLETED,
                    extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
                    model_name="test-model",
                    vision_model_name=None,
                    prompt_versions={"identify": "1"},
                    review_issues=(),
                    devices=(bundle,),
                )

        async with sessions() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session, now=lambda: now)
            result = await repository.finalize(
                claimed.id,
                "worker-a",
                claimed.generation,
                status=BidDeviceLibraryStatus.COMPLETED,
                extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
                model_name="test-model",
                vision_model_name="vision-model",
                prompt_versions={"identify": "1"},
                review_issues=(),
                devices=(bundle,),
            )
            assert result.status is BidDeviceLibraryStatus.COMPLETED
            assert result.vision_model_name == "vision-model"

        async with sessions() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session)
            total, facts = await repository.list_facts(claimed.id, device_id, 0, 50)
            assert total == 1
            assert facts[0].fact_text == "用途：临床监护"

        # 设备发布与分类任务必须处于同一事务；查询同时验证文档/设备归属边界。
        async with sessions() as session:
            repository = SqlAlchemyBidDeviceCategoryClassificationRepository(session)
            analysis = await repository.get_by_document_and_device(
                document_id,
                device_id,
            )
            total, analyses = await repository.list_by_document(
                document_id,
                offset=0,
                limit=50,
            )
            assert analysis is not None
            assert analysis.status is BidDeviceCategoryClassificationStatus.QUEUED
            assert total == 1
            assert analyses == (analysis,)

        async with sessions() as session:
            analyses = tuple(
                (
                    await session.scalars(
                        select(BidDeviceCategoryClassificationAnalysisModel).where(
                            BidDeviceCategoryClassificationAnalysisModel.device_id
                            == device_id
                        )
                    )
                ).all()
            )
            assert len(analyses) == 1

        # 模拟一次带视觉审计值的失败终态，验证显式 retry 会清理旧设备子树和
        # 视觉模型名；生产代码不会自动重跑任何历史终态任务。
        async with sessions() as session:
            await session.execute(
                update(BidDeviceLibraryExtractionModel)
                .where(BidDeviceLibraryExtractionModel.id == claimed.id)
                .values(
                    status=BidDeviceLibraryStatus.FAILED.value,
                    extraction_path=None,
                    vision_model_name="vision-model",
                    failure_stage=BidDeviceLibraryFailureStage.VISION.value,
                    error_code="TABLE_VISION_IDENTIFICATION_FAILED",
                )
            )
            await session.commit()
        async with sessions() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session)
            retried = await repository.retry_failed(claimed.id)
            total, devices = await repository.list_devices(claimed.id, 0, 50)
            assert retried.status is BidDeviceLibraryStatus.WAITING_FOR_SECTION
            assert retried.vision_model_name is None
            assert total == 0
            assert devices == ()
    finally:
        async with sessions() as session:
            await session.execute(
                delete(BidDeviceLibraryExtractionModel).where(
                    BidDeviceLibraryExtractionModel.document_id == document_id
                )
            )
            await session.execute(
                delete(BidDocumentSectionAnalysisModel).where(
                    BidDocumentSectionAnalysisModel.id == section_id
                )
            )
            await session.execute(
                delete(BidDocumentModel).where(BidDocumentModel.id == document_id)
            )
            await session.commit()
        await engine.dispose()
