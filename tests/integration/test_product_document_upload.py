from __future__ import annotations

import asyncio
import hashlib
import io
import os
import zipfile
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.dependencies import build_minio_object_storage
from app.domain.ori_document import DocumentFormat
from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.infrastructure.db.models.product_document_scope import (
    ProductScopeAnalysisModel,
    ProductScopeAnalysisStepModel,
    ProductScopeHumanReviewModel,
)
from app.main import create_app
from app.shared.config import Settings, get_settings


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
DOCX_FILE_EXTENSION = ".docx"
TEST_BUCKET_PREFIX = "bid-agent-integration"


pytestmark = pytest.mark.integration


def build_docx_content() -> bytes:
    """构造用于实际对象存储和数据库链路的最小 DOCX 文件。"""
    destination = io.BytesIO()
    with zipfile.ZipFile(destination, mode="w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("_rels/.rels", "<Relationships/>")
        archive.writestr("word/document.xml", "<w:document/>")
    return destination.getvalue()


VALID_DOCX = build_docx_content()


def _integration_tests_enabled() -> bool:
    return os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) == "1"


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with local PostgreSQL and MinIO configuration.",
)
def test_upload_product_docx_persists_metadata_and_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bucket_name = f"{TEST_BUCKET_PREFIX}-{uuid4().hex}"
    file_name = f"integration-{uuid4().hex}{DOCX_FILE_EXTENSION}"
    document_id: UUID | None = None

    monkeypatch.setenv("MINIO_BUCKET_NAME", bucket_name)
    get_settings.cache_clear()
    settings = get_settings()

    try:
        with TestClient(create_app()) as client:
            response = client.post(
                "/api/v1/products/documents",
                files={"file": (file_name, io.BytesIO(VALID_DOCX), DOCX_CONTENT_TYPE)},
            )

        assert response.status_code == 201
        response_body = response.json()
        document_id = UUID(response_body["id"])
        assert response_body["file_name"] == file_name
        assert response_body["file_format"] == DocumentFormat.DOCX.value
        assert response_body["file_hash"] == hashlib.sha256(VALID_DOCX).hexdigest()
        assert response_body["version"] == 1
        assert response_body["page_count"] is None
    finally:
        asyncio.run(_delete_test_metadata(settings.database_url, document_id))
        _delete_test_bucket(bucket_name, settings)
        get_settings.cache_clear()


async def _delete_test_metadata(database_url: str, document_id: UUID | None) -> None:
    if document_id is None:
        return

    engine = create_async_engine(database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            analysis_ids = select(ProductScopeAnalysisModel.id).where(
                ProductScopeAnalysisModel.document_id == document_id
            )
            await session.execute(
                delete(ProductScopeHumanReviewModel).where(
                    ProductScopeHumanReviewModel.analysis_id.in_(analysis_ids)
                )
            )
            await session.execute(
                delete(ProductScopeAnalysisStepModel).where(
                    ProductScopeAnalysisStepModel.analysis_id.in_(analysis_ids)
                )
            )
            await session.execute(
                delete(ProductScopeAnalysisModel).where(
                    ProductScopeAnalysisModel.document_id == document_id
                )
            )
            await session.execute(
                delete(OriDocumentModel).where(OriDocumentModel.id == document_id)
            )
            await session.commit()
    finally:
        await engine.dispose()


def _delete_test_bucket(bucket_name: str, settings: Settings) -> None:
    storage = build_minio_object_storage(settings)
    client = storage._client  # noqa: SLF001 - 仅在测试清理唯一存储桶时访问私有字段。
    if not client.bucket_exists(bucket_name):
        return
    for object_info in client.list_objects(bucket_name, recursive=True):
        client.remove_object(bucket_name, object_info.object_name)
    client.remove_bucket(bucket_name)
