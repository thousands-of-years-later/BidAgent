from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_ir_normalizer import (
    MinerUDocumentIRNormalizer,
)
from app.shared.config import get_settings


RUN_INTEGRATION_TESTS_ENV = "RUN_INTEGRATION_TESTS"
MINERU_TEST_PDF_ENV = "MINERU_TEST_PDF"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_official_mineru_api_returns_normalizable_structured_json() -> None:
    """显式启用后产生一次真实官方解析任务，不接触数据库和对象存储。"""
    if os.getenv(RUN_INTEGRATION_TESTS_ENV) != "1":
        pytest.skip(f"Set {RUN_INTEGRATION_TESTS_ENV}=1 to run remote integration")
    raw_path = os.getenv(MINERU_TEST_PDF_ENV)
    if not raw_path:
        pytest.skip(f"Set {MINERU_TEST_PDF_ENV} to a real PDF path")
    document_path = Path(raw_path).expanduser().resolve(strict=True)
    if document_path.suffix.casefold() != ".pdf":
        raise ValueError(f"{MINERU_TEST_PDF_ENV} must point to a PDF file")

    settings = get_settings()
    if settings.mineru_api_token is None:
        pytest.skip("MINERU_API_TOKEN is not configured in .env")
    client = MinerUApiClient(
        base_url=settings.mineru_base_url,
        api_token=settings.mineru_api_token,
        model_version=settings.mineru_model_version,
        language=settings.mineru_language,
        is_ocr=settings.mineru_is_ocr,
        enable_formula=settings.mineru_enable_formula,
        enable_table=settings.mineru_enable_table,
        connect_timeout_seconds=settings.mineru_connect_timeout_seconds,
        read_timeout_seconds=settings.mineru_read_timeout_seconds,
        upload_timeout_seconds=settings.mineru_upload_timeout_seconds,
        poll_interval_seconds=settings.mineru_poll_interval_seconds,
        task_timeout_seconds=settings.mineru_task_timeout_seconds,
        max_result_bytes=settings.mineru_max_result_bytes,
        max_retries=settings.mineru_max_retries,
        retry_backoff_seconds=settings.mineru_retry_backoff_seconds,
    )
    with document_path.open("rb") as source:
        result = await client.parse_pdf(document_path.name, source)

    document_ir = MinerUDocumentIRNormalizer().normalize(
        document_id="official-mineru-smoke-test",
        middle_json=result.middle_json,
        content_list=result.content_list,
        parser_version=result.parser_version,
        parser_backend=result.parser_backend,
    )

    assert document_ir.page_count > 0
    assert document_ir.parser_version == "official-api-v4"
    assert document_ir.parser_backend == settings.mineru_model_version
