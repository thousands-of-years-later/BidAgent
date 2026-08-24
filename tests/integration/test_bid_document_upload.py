from __future__ import annotations

import asyncio
import io
import os
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.dependencies import build_minio_object_storage
from app.infrastructure.db.models.bid_document import BidDocumentModel
from app.infrastructure.db.models.bid_document_section import (
    BidDocumentSectionAnalysisModel,
)
from app.infrastructure.db.models.bid_device_library import (
    BidDeviceLibraryExtractionModel,
)
from app.infrastructure.db.session import get_session_factory
from app.main import create_app
from app.shared.config import Settings, get_settings
from app.shared.constants import BID_DOCUMENT_OBJECT_KEY_PREFIX


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
TEST_BUCKET_PREFIX = "bid-doc-int"
VALID_PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"


pytestmark = pytest.mark.integration


def _integration_tests_enabled() -> bool:
    return os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) == "1"


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated PostgreSQL and MinIO.",
)
def test_concurrent_bid_uploads_use_selected_type_and_reject_type_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bucket_name = f"{TEST_BUCKET_PREFIX}-{uuid4().hex[:16]}"
    file_name = f"bid-input-招标文件-{uuid4().hex}.pdf"
    monkeypatch.setenv("MINIO_BUCKET_NAME", bucket_name)
    get_settings.cache_clear()
    settings = get_settings()

    try:
        first, changed, retry, conflict = asyncio.run(_upload_scenario(file_name))

        assert first.status_code == 201
        assert changed.status_code == 201
        assert retry.status_code == 200
        assert conflict.status_code == 409
        assert {first.json()["version"], changed.json()["version"]} == {1, 2}
        assert first.json()["document_type"] == "TENDER_DOCUMENT"
        assert changed.json()["document_type"] == "TENDER_DOCUMENT"
        assert first.json()["analysis_status"] == "QUEUED"
        assert changed.json()["analysis_status"] == "QUEUED"
        assert retry.json()["id"] == first.json()["id"]
        assert retry.json()["analysis_id"] == first.json()["analysis_id"]
        assert first.json()["device_library_status"] == "WAITING_FOR_SECTION"
        assert retry.json()["device_library_analysis_id"] == first.json()["device_library_analysis_id"]
        assert conflict.json() == {
            "detail": "同名同内容文件已存在，且指定的 document_type 与现有记录不一致。"
        }

        snapshots = asyncio.run(
            _load_snapshots(settings.database_url, file_name)
        )
        assert [item.version for item in snapshots] == [1, 2]
        assert all(item.file_format == "PDF" for item in snapshots)
        assert all(item.document_type == "TENDER_DOCUMENT" for item in snapshots)
        assert asyncio.run(
            _count_analysis_rows(
                settings.database_url,
                tuple(item.id for item in snapshots),
            )
        ) == 2

        storage = build_minio_object_storage(settings)
        object_keys = {
            item.object_name
            for item in storage._client.list_objects(bucket_name, recursive=True)  # noqa: SLF001
        }
        assert len(object_keys) == 2
        assert all(
            key.startswith(f"{BID_DOCUMENT_OBJECT_KEY_PREFIX}/")
            for key in object_keys
        )
    finally:
        # TestClient/ASGI 事件循环关闭后不得让进程级异步连接池泄漏给下一个测试。
        get_session_factory.cache_clear()
        asyncio.run(_delete_test_metadata(settings.database_url, file_name))
        _delete_test_bucket(bucket_name, settings)
        get_settings.cache_clear()


async def _upload_scenario(
    file_name: str,
) -> tuple[httpx.Response, httpx.Response, httpx.Response, httpx.Response]:
    """并发发送两个版本，再验证同类型幂等与异类型冲突。"""
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        first, changed = await asyncio.gather(
            client.post(
                "/api/v1/bid-documents",
                data={"document_type": "TENDER_DOCUMENT"},
                files={"file": (file_name, io.BytesIO(VALID_PDF), "application/pdf")},
            ),
            client.post(
                "/api/v1/bid-documents",
                data={"document_type": "TENDER_DOCUMENT"},
                files={
                    "file": (
                        file_name,
                        io.BytesIO(VALID_PDF + b"changed"),
                        "application/pdf",
                    )
                },
            ),
        )
        retry = await client.post(
            "/api/v1/bid-documents",
            data={"document_type": "TENDER_DOCUMENT"},
            files={"file": (file_name, io.BytesIO(VALID_PDF), "application/pdf")},
        )
        conflict = await client.post(
            "/api/v1/bid-documents",
            data={"document_type": "DEVICE_PARAMETER_DOCUMENT"},
            files={"file": (file_name, io.BytesIO(VALID_PDF), "application/pdf")},
        )
    return first, changed, retry, conflict


async def _load_snapshots(
    database_url: str,
    file_name: str,
) -> list[BidDocumentModel]:
    engine = create_async_engine(database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            statement = (
                select(BidDocumentModel)
                .where(BidDocumentModel.file_name == file_name)
                .order_by(BidDocumentModel.version)
            )
            return list(await session.scalars(statement))
    finally:
        await engine.dispose()


async def _count_analysis_rows(
    database_url: str,
    document_ids: tuple[UUID, ...],
) -> int:
    engine = create_async_engine(database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            statement = select(BidDocumentSectionAnalysisModel.id).where(
                BidDocumentSectionAnalysisModel.document_id.in_(document_ids)
            )
            return len(tuple(await session.scalars(statement)))
    finally:
        await engine.dispose()


async def _delete_test_metadata(database_url: str, file_name: str) -> None:
    engine = create_async_engine(database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            document_ids = select(BidDocumentModel.id).where(
                BidDocumentModel.file_name == file_name
            )
            await session.execute(
                delete(BidDeviceLibraryExtractionModel).where(
                    BidDeviceLibraryExtractionModel.document_id.in_(document_ids)
                )
            )
            await session.execute(
                delete(BidDocumentSectionAnalysisModel).where(
                    BidDocumentSectionAnalysisModel.document_id.in_(document_ids)
                )
            )
            await session.execute(
                delete(BidDocumentModel).where(BidDocumentModel.file_name == file_name)
            )
            await session.commit()
    finally:
        await engine.dispose()


def _delete_test_bucket(bucket_name: str, settings: Settings) -> None:
    storage = build_minio_object_storage(settings)
    client = storage._client  # noqa: SLF001 - 仅用于清理唯一的测试桶。
    if not client.bucket_exists(bucket_name):
        return
    for object_info in client.list_objects(bucket_name, recursive=True):
        client.remove_object(bucket_name, object_info.object_name)
    client.remove_bucket(bucket_name)
