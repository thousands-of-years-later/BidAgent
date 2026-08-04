"""产品文档单产品/多型号判定的端到端测试。

上传真实 PDF 或 DOCX，在进程内执行完整判定流水线（标题 → MinerU 解析 → 前 10 页
→ 前 20 页），并把解析出的产品名称/型号打印到控制台，便于人工核对。

运行前提（与 doc/产品文档型号判定.md 一致）：
- PostgreSQL、MinIO、MinerU 已启动，数据库迁移已执行；
- .env 中配置了 DEEPSEEK_API_KEY；
- 请先停止 product_scope_worker，本测试在进程内直接执行流水线，
  避免与 Worker 争抢同一分析任务。

用法：
    $env:RUN_INTEGRATION_TESTS=1
    $env:PRODUCT_SCOPE_TEST_DOCUMENT="D:\\docs\\ECG-1200.docx"
    .\\.venv\\Scripts\\python.exe -m pytest tests/integration/test_product_document_scope_e2e.py -s -v

可选环境变量：
- PRODUCT_SCOPE_TEST_TIMEOUT_SECONDS：整条流水线超时（默认 1800 秒）。

重复运行同一文件会复用文档和分析记录，并重新执行整条流水线覆盖结果。
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

from uuid import UUID

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import Headers, UploadFile

from app.application.classify_product_document_scope import (
    RunProductScopeAnalysisHandler,
    StartProductScopeAnalysisHandler,
)
from app.application.ingest_document import (
    UploadProductDocumentCommand,
    UploadProductDocumentHandler,
)
from app.domain.product_document_scope import (
    ProductScopeAnalysis,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)
from app.infrastructure.db.repositories.ori_document_repository import (
    SqlAlchemyOriDocumentRepository,
)
from app.infrastructure.db.repositories.product_scope_analysis_repository import (
    SqlAlchemyProductScopeAnalysisRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.deepseek_product_scope_analyzer import (
    DeepSeekProductScopeAnalyzer,
)
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_parser import MinerUDocumentParser
from app.infrastructure.storage.minio_factory import build_minio_object_storage
from app.shared.config import Settings, get_settings
from app.shared.constants import (
    DOCX_FILE_EXTENSION,
    DOCX_MEDIA_TYPE,
    PDF_FILE_EXTENSION,
    PDF_MEDIA_TYPE,
)
from app.shared.exceptions import ObjectStorageUnavailableError


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
DOCUMENT_PATH_ENVIRONMENT_VARIABLE = "PRODUCT_SCOPE_TEST_DOCUMENT"
LEGACY_PDF_PATH_ENVIRONMENT_VARIABLE = "PRODUCT_SCOPE_TEST_PDF"
TIMEOUT_ENVIRONMENT_VARIABLE = "PRODUCT_SCOPE_TEST_TIMEOUT_SECONDS"
DEFAULT_PIPELINE_TIMEOUT_SECONDS = 30 * 60
STATUS_POLL_INTERVAL_SECONDS = 2.0

# 与 product_scope_worker 保持一致：这些异常属于任务失败而非业务未知。
KNOWN_ANALYSIS_FAILURES = (
    httpx.HTTPError,
    TimeoutError,
    ValueError,
    RuntimeError,
    ObjectStorageUnavailableError,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) != "1",
        reason="Set RUN_INTEGRATION_TESTS=1 with local PostgreSQL configuration.",
    ),
]


class TestProductDocumentScopeE2E:
    """上传产品 PDF 或 DOCX 并执行完整判定流水线，在控制台输出解析结果。"""

    def test_upload_and_print_parsed_products(self) -> None:
        document_path = os.getenv(DOCUMENT_PATH_ENVIRONMENT_VARIABLE) or os.getenv(
            LEGACY_PDF_PATH_ENVIRONMENT_VARIABLE
        )
        if not document_path:
            pytest.skip(
                "Set PRODUCT_SCOPE_TEST_DOCUMENT to a real PDF or DOCX path"
            )
        document_file = Path(document_path)
        if not document_file.is_file():
            pytest.fail(f"测试文档不存在: {document_file}")
        media_type = _media_type_for_test_document(document_file)
        settings = get_settings()
        if settings.deepseek_api_key is None:
            pytest.skip("DEEPSEEK_API_KEY is not configured in .env")
        asyncio.run(_run_e2e(document_file, media_type, settings))


async def _run_e2e(
    document_path: Path,
    media_type: str,
    settings: Settings,
) -> None:
    """上传、创建任务、执行流水线并打印最终产品结论。"""
    session_factory = get_session_factory()
    storage = build_minio_object_storage(settings)
    parser = MinerUDocumentParser(
        storage=storage,
        client=MinerUApiClient(
            base_url=settings.mineru_base_url,
            backend=settings.mineru_backend,
            connect_timeout_seconds=settings.mineru_connect_timeout_seconds,
            read_timeout_seconds=settings.mineru_read_timeout_seconds,
            poll_interval_seconds=settings.mineru_poll_interval_seconds,
            task_timeout_seconds=settings.mineru_task_timeout_seconds,
            max_result_bytes=settings.mineru_max_result_bytes,
        ),
    )
    analyzer = DeepSeekProductScopeAnalyzer(
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.deepseek_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
        chunk_overlap_characters=settings.deepseek_chunk_overlap_characters,
    )

    _print_header(document_path)

    async with session_factory() as session:
        upload_handler = UploadProductDocumentHandler(
            repository=SqlAlchemyOriDocumentRepository(session),
            object_storage=storage,
            max_upload_size_bytes=settings.product_document_max_upload_size_bytes,
            upload_chunk_size_bytes=settings.product_document_upload_chunk_size_bytes,
        )
        with document_path.open("rb") as document_file:
            upload_file = UploadFile(
                filename=document_path.name,
                file=document_file,
                headers=Headers({"content-type": media_type}),
            )
            uploaded = await upload_handler.execute(
                UploadProductDocumentCommand(file=upload_file)
            )
        document = uploaded.document
        analysis = await StartProductScopeAnalysisHandler(
            SqlAlchemyOriDocumentRepository(session),
            SqlAlchemyProductScopeAnalysisRepository(session),
        ).execute(document.id)

    _print("文档已就绪")
    _print(f"  created: {uploaded.created}（False 表示复用已存在文档）")
    _print(f"  document_id: {document.id}")
    _print(f"  file_name: {document.file_name}")
    _print(f"  version: {document.version}")
    _print("分析任务已创建")
    _print(f"  analysis_id: {analysis.id}")
    _print(f"  status: {analysis.status.value}")

    if analysis.status not in {
        ProductScopeAnalysisStatus.QUEUED,
        ProductScopeAnalysisStatus.COMPLETED,
        ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW,
        ProductScopeAnalysisStatus.FAILED,
    }:
        # 非终态且非 QUEUED 说明任务正被其他执行者（如未停止的 Worker）处理。
        raise AssertionError(
            "分析任务正被其他执行者领取，请先停止 product_scope_worker 再运行本测试"
        )
    _print("开始执行判定流水线（标题 → 前10页 → 前20页），正在解析并调用 LLM…")

    watcher = asyncio.create_task(_watch_status(session_factory, analysis.id))
    timeout_seconds = float(
        os.getenv(
            TIMEOUT_ENVIRONMENT_VARIABLE,
            str(DEFAULT_PIPELINE_TIMEOUT_SECONDS),
        )
    )
    started = datetime.now(UTC)
    try:
        async with session_factory() as session:
            handler = RunProductScopeAnalysisHandler(
                SqlAlchemyOriDocumentRepository(session),
                SqlAlchemyProductScopeAnalysisRepository(session),
                parser,
                analyzer,
            )
            await asyncio.wait_for(handler.execute(analysis.id), timeout_seconds)
    except asyncio.TimeoutError:
        raise AssertionError(
            f"流水线超过 {timeout_seconds:.0f} 秒未结束，请检查 MinerU 是否正常"
        ) from None
    except KNOWN_ANALYSIS_FAILURES as error:
        # 与 Worker 一致：仅保存异常类型，任务可稍后通过 retry 接口重试；
        # 但控制台打印完整异常消息，方便定位外部依赖故障。
        async with session_factory() as session:
            await SqlAlchemyProductScopeAnalysisRepository(session).mark_failed(
                analysis.id, type(error).__name__
            )
        _print(
            f"  异常消息: {type(error).__name__}: {error}\n"
            "  提示: 如为 MinerU 任务失败，请检查容器日志确认模型是否完整，"
            "例如: docker logs bid-agent-mineru-1 --tail 50"
        )
        raise AssertionError(
            f"分析失败（{type(error).__name__}: {error}）"
        ) from error
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)

    elapsed_seconds = (datetime.now(UTC) - started).total_seconds()
    async with session_factory() as session:
        result = await SqlAlchemyProductScopeAnalysisRepository(session).get_by_id(
            analysis.id
        )
    if result is None:
        raise AssertionError("分析记录意外丢失")
    _print_result(result, elapsed_seconds)
    _assert_parsed_products(result)


async def _watch_status(
    session_factory: async_sessionmaker[AsyncSession],
    analysis_id: UUID,
) -> None:
    """轮询持久化状态并在控制台打印阶段迁移。"""
    last_status: ProductScopeAnalysisStatus | None = None
    while True:
        async with session_factory() as session:
            analysis = await SqlAlchemyProductScopeAnalysisRepository(
                session
            ).get_by_id(analysis_id)
        status = analysis.status if analysis is not None else None
        if status is not None and status is not last_status:
            _print(f"  分析阶段 → {status.value}")
            last_status = status
        if status in {
            ProductScopeAnalysisStatus.COMPLETED,
            ProductScopeAnalysisStatus.FAILED,
            ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW,
        }:
            return
        await asyncio.sleep(STATUS_POLL_INTERVAL_SECONDS)


def _print_result(result: ProductScopeAnalysis, elapsed_seconds: float) -> None:
    _print_separator()
    _print("判定结果")
    _print(f"  状态: {result.status.value}")
    _print(f"  机器结论: {result.machine_decision.value}")
    _print(f"  最终结论: {result.final_decision.value}")
    _print(
        "  来源阶段: "
        f"{result.source_stage.value if result.source_stage is not None else '-'}"
    )
    _print(f"  解析页数: {result.page_count if result.page_count is not None else '-'}")
    if result.error_code is not None:
        _print(f"  错误代码: {result.error_code}")
    _print("  解析产品:")
    if result.products:
        for index, product in enumerate(result.products, start=1):
            _print(
                f"    {index}. 产品名称: {product.name or '-'}  "
                f"型号: {product.model or '-'}"
            )
    else:
        _print("    （无）")
    _print(f"  耗时: {elapsed_seconds:.1f} 秒")
    _print("排障信息")
    _print(f"  analysis_id: {result.id}")
    _print(f"  document_id: {result.document_id}")
    for key in (
        "middle_json_object_key",
        "content_list_object_key",
        "document_ir_object_key",
    ):
        value = getattr(result, key)
        if value is not None:
            _print(f"  {key}: {value}")


def _assert_parsed_products(result: ProductScopeAnalysis) -> None:
    if result.status is ProductScopeAnalysisStatus.FAILED:
        raise AssertionError(f"分析任务失败（{result.error_code}）")
    if result.status is ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW:
        raise AssertionError("机器无法确定产品数量，需要人工复核（未输出产品名）")
    assert result.status is ProductScopeAnalysisStatus.COMPLETED
    assert result.final_decision in {
        ProductScopeDecision.SINGLE,
        ProductScopeDecision.MULTIPLE,
    }
    assert result.products, "COMPLETED 结论必须包含产品"


def _media_type_for_test_document(document_path: Path) -> str:
    suffix = document_path.suffix.lower()
    if suffix == PDF_FILE_EXTENSION:
        return PDF_MEDIA_TYPE
    if suffix == DOCX_FILE_EXTENSION:
        return DOCX_MEDIA_TYPE
    raise AssertionError("测试文档必须以 .pdf 或 .docx 结尾")


def _print_header(document_path: Path) -> None:
    _print_separator()
    _print("产品文档型号判定 · 端到端测试")
    _print(f"  文档: {document_path}")
    _print("  请确认 PostgreSQL/MinIO/MinerU 已启动且 product_scope_worker 未运行")
    _print_separator()


def _print_separator() -> None:
    _print("=" * 60)


def _print(text: str) -> None:
    print(text, flush=True)
