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
    $env:PRODUCT_SCOPE_TEST_DOCUMENT="D:\\docs\\ECG-1200.pdf"   # 支持 .pdf 和 .docx
    .\\.venv\\Scripts\\python.exe -m pytest tests/integration/test_product_document_scope_e2e.py -s -v

注意：
- 旧环境变量名 PRODUCT_SCOPE_TEST_PDF 仍可作为别名使用。
- PDF 使用 MinerU；DOCX 由本地 python-docx 与 OOXML 解析器处理，
  不依赖 MinerU 的 Office 后端。

可选环境变量：
- PRODUCT_SCOPE_TEST_TIMEOUT_SECONDS：整条流水线超时（默认 1800 秒）。
- PRODUCT_SCOPE_TEST_MAX_ATTEMPTS：外部依赖失败时的最大尝试次数（默认 3）。

重复运行同一文件会复用文档和分析记录，并重新执行整条流水线覆盖结果。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
from datetime import UTC, datetime
from pathlib import Path, PurePath
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import Headers, UploadFile

from app.application.classify_product_document_scope import (
    DOCUMENT_TITLE_EVIDENCE_ID,
    FIRST_ANALYSIS_PAGE_LIMIT,
    FIRST_STRUCTURE_TITLE_LIMIT,
    RunProductScopeAnalysisHandler,
    SECOND_ANALYSIS_PAGE_LIMIT,
    SECOND_STRUCTURE_TITLE_LIMIT,
    StartProductScopeAnalysisHandler,
    THIRD_STRUCTURE_TITLE_LIMIT,
)
from app.application.ingest_document import (
    UploadProductDocumentCommand,
    UploadProductDocumentHandler,
)
from app.application.ports.object_storage import ObjectStorage
from app.domain.product_document_scope import (
    ProductScopeAnalysis,
    ProductScopeAnalysisStage,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)
from app.infrastructure.db.models.product_document_scope import (
    ProductScopeAnalysisStepModel,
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
from app.infrastructure.parsing.document_parser_router import FormatRoutingDocumentParser
from app.infrastructure.parsing.docx_document_parser import DocxDocumentParser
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
DEFAULT_PIPELINE_MAX_ATTEMPTS = 3
ATTEMPTS_ENVIRONMENT_VARIABLE = "PRODUCT_SCOPE_TEST_MAX_ATTEMPTS"
STATUS_POLL_INTERVAL_SECONDS = 2.0
STAGE_DISPLAY_NAMES = {
    ProductScopeAnalysisStage.DOCUMENT_TITLE: "标题判定",
    ProductScopeAnalysisStage.FIRST_10_PAGES: "前10页",
    ProductScopeAnalysisStage.FIRST_20_PAGES: "前20页",
    ProductScopeAnalysisStage.FIRST_10_STRUCTURE_UNITS: "前10个标题结构",
    ProductScopeAnalysisStage.FIRST_20_STRUCTURE_UNITS: "前20个标题结构",
    ProductScopeAnalysisStage.FIRST_30_STRUCTURE_UNITS: "前30个标题结构",
    ProductScopeAnalysisStage.HUMAN_REVIEW: "人工复核",
}
# 与 collect_candidates 的页面窗口规则保持一致，用于重建发送给 LLM 的候选集。
PAGE_LIMIT_BY_STAGE = {
    ProductScopeAnalysisStage.FIRST_10_PAGES: FIRST_ANALYSIS_PAGE_LIMIT,
    ProductScopeAnalysisStage.FIRST_20_PAGES: SECOND_ANALYSIS_PAGE_LIMIT,
}
STRUCTURE_TITLE_LIMIT_BY_STAGE = {
    ProductScopeAnalysisStage.FIRST_10_STRUCTURE_UNITS: FIRST_STRUCTURE_TITLE_LIMIT,
    ProductScopeAnalysisStage.FIRST_20_STRUCTURE_UNITS: SECOND_STRUCTURE_TITLE_LIMIT,
    ProductScopeAnalysisStage.FIRST_30_STRUCTURE_UNITS: THIRD_STRUCTURE_TITLE_LIMIT,
}
SUPPORTED_DOCUMENT_EXTENSIONS = frozenset({PDF_FILE_EXTENSION, DOCX_FILE_EXTENSION})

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
    parser = FormatRoutingDocumentParser(
        pdf_parser=MinerUDocumentParser(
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
        ),
        docx_parser=DocxDocumentParser(storage=storage),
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

    timeout_seconds = float(
        os.getenv(
            TIMEOUT_ENVIRONMENT_VARIABLE,
            str(DEFAULT_PIPELINE_TIMEOUT_SECONDS),
        )
    )
    max_attempts = int(
        os.getenv(
            ATTEMPTS_ENVIRONMENT_VARIABLE,
            str(DEFAULT_PIPELINE_MAX_ATTEMPTS),
        )
    )
    started = datetime.now(UTC)
    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        last_error = None
        if attempt > 1:
            _print(f"第 {attempt} 次尝试（外部依赖失败自动重试）…")
        watcher = asyncio.create_task(_watch_status(session_factory, analysis.id))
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
            # 与 Worker 一致：仅保存异常类型；控制台打印完整消息便于定位。
            last_error = error
            _print(f"  ⚠ 第 {attempt} 次尝试失败: {type(error).__name__}: {error}")
            async with session_factory() as session:
                repository = SqlAlchemyProductScopeAnalysisRepository(session)
                await repository.mark_failed(analysis.id, type(error).__name__)
                if attempt < max_attempts:
                    # 与 retry 接口语义一致：FAILED 任务重新入队后从头执行。
                    await repository.retry_failed(analysis.id)
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        if last_error is None:
            break

    if last_error is not None:
        _print(_failure_hint(last_error))
        raise AssertionError(
            f"分析失败（{type(last_error).__name__}: {last_error}）"
        ) from last_error

    elapsed_seconds = (datetime.now(UTC) - started).total_seconds()
    async with session_factory() as session:
        result = await SqlAlchemyProductScopeAnalysisRepository(session).get_by_id(
            analysis.id
        )
    if result is None:
        raise AssertionError("分析记录意外丢失")
    _print_result(result, elapsed_seconds)
    await _print_llm_selected_evidence(
        session_factory=session_factory,
        analysis_id=analysis.id,
        file_name=document.file_name,
        storage=storage,
        document_ir_object_key=result.document_ir_object_key,
    )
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


async def _print_llm_selected_evidence(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    analysis_id: UUID,
    file_name: str,
    storage: ObjectStorage,
    document_ir_object_key: str | None,
) -> None:
    """打印各阶段发送给 LLM 的标题/目录候选集及选定结果（每个阶段只显示最新一次尝试）。"""
    async with session_factory() as session:
        steps = (
            await session.execute(
                select(ProductScopeAnalysisStepModel)
                .where(ProductScopeAnalysisStepModel.analysis_id == analysis_id)
                .order_by(
                    ProductScopeAnalysisStepModel.stage,
                    ProductScopeAnalysisStepModel.attempt_number,
                )
            )
        ).scalars().all()
    if not steps:
        return

    latest_by_stage: dict[str, ProductScopeAnalysisStepModel] = {}
    for step in steps:
        # 记录已按 attempt_number 升序，后覆盖即为该阶段最新一次尝试。
        latest_by_stage[step.stage] = step

    block_texts = await _load_block_texts(storage, document_ir_object_key)
    _print_separator()
    _print("发送给 LLM 的标题/目录候选集与选定证据")
    if block_texts:
        distribution: dict[str, int] = {}
        physical_pages = {physical_page for _, _, physical_page in block_texts.values()}
        for block_type, _text, _physical_page in block_texts.values():
            distribution[block_type] = distribution.get(block_type, 0) + 1
        _print(
            f"  解析统计: {len(physical_pages)} 页, "
            f"块类型分布={dict(sorted(distribution.items()))}"
        )
    elif document_ir_object_key:
        _print("  解析统计: 无法读取 DocumentIR（对象缺失或格式异常）")
    for stage_value, step in latest_by_stage.items():
        stage = ProductScopeAnalysisStage(stage_value)
        display_name = STAGE_DISPLAY_NAMES.get(stage, stage_value)
        _print(f"  [{display_name}] 结论={step.decision}")
        selected_ids = frozenset(step.candidate_block_ids or [])
        candidate_ids = _candidate_block_ids(block_texts, stage)
        if stage is ProductScopeAnalysisStage.DOCUMENT_TITLE:
            _print(f"    - [TITLE(文件名)] {_title_from_file_name(file_name)}")
        elif candidate_ids:
            _print(f"    发送候选 {len(candidate_ids)} 个：")
            for block_id in candidate_ids:
                label, text = _evidence_text(block_id, file_name, block_texts)
                mark = "已选" if block_id in selected_ids else "未选"
                _print(f"      [{mark}] [{label}] {_truncate(text)}")
        else:
            _print("    （发送候选为空：页面窗口内没有标题或目录块）")
        output = step.output_json or {}
        reason = output.get("reason")
        if reason:
            _print(f"    依据: {_truncate(str(reason), 200)}")
        for product in output.get("products") or []:
            name = product.get("name") or "-"
            model = product.get("model") or "-"
            _print(f"    提取产品: 名称={name}  型号={model}")


async def _load_block_texts(
    storage: ObjectStorage,
    document_ir_object_key: str | None,
) -> dict[str, tuple[str, str, int | None, int]]:
    """从 MinIO 加载 DocumentIR 并建立 block_id 到（类型, 文本, 物理页码）的映射。"""
    if not document_ir_object_key:
        return {}
    buffer = io.BytesIO()
    try:
        await storage.download_to(document_ir_object_key, buffer)
    except ObjectStorageUnavailableError:
        return {}
    buffer.seek(0)
    try:
        document_ir = json.load(buffer)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    block_texts: dict[str, tuple[str, str, int | None, int]] = {}
    for fallback_document_order, page in enumerate(document_ir.get("pages", []), start=1):
        raw_physical_page = page.get("physical_page_number")
        physical_page = (
            int(raw_physical_page) if raw_physical_page is not None else None
        )
        document_order = int(
            page.get("document_order") or fallback_document_order
        )
        for block in page.get("blocks", []):
            block_id = block.get("id")
            if isinstance(block_id, str):
                block_texts[block_id] = (
                    str(block.get("type") or "?"),
                    str(block.get("text") or ""),
                    physical_page,
                    document_order,
                )
    return block_texts


def _candidate_block_ids(
    block_texts: dict[str, tuple[str, str, int | None, int]],
    stage: ProductScopeAnalysisStage,
) -> list[str]:
    """按 ScopeEvidenceBuilder.collect_candidates 规则重建发送给 LLM 的候选集。

    候选 = 指定页面窗口内（前 10 或前 20 物理页）的全部 TITLE/INDEX 块。
    """
    limit = PAGE_LIMIT_BY_STAGE.get(stage)
    if limit is not None:
        return [
            block_id
            for block_id, (block_type, _text, physical_page, _document_order) in block_texts.items()
            if block_type in {"TITLE", "INDEX"}
            and physical_page is not None
            and physical_page <= limit
        ]

    title_limit = STRUCTURE_TITLE_LIMIT_BY_STAGE.get(stage)
    if title_limit is None:
        return []
    candidate_ids: list[str] = []
    title_count = 0
    for block_id, (block_type, _text, _physical_page, _document_order) in block_texts.items():
        if block_type == "INDEX":
            candidate_ids.append(block_id)
        elif block_type == "TITLE" and title_count < title_limit:
            candidate_ids.append(block_id)
            title_count += 1
    return candidate_ids


def _evidence_text(
    block_id: str,
    file_name: str,
    block_texts: dict[str, tuple[str, str, int | None, int]],
) -> tuple[str, str]:
    """把块 ID 解析为可展示的（类型, 文本），标题阶段使用文件名。"""
    if block_id == DOCUMENT_TITLE_EVIDENCE_ID:
        return "TITLE(文件名)", _title_from_file_name(file_name)
    entry = block_texts.get(block_id)
    if entry is None:
        return "未知块", block_id
    return entry[0], entry[1]


def _title_from_file_name(file_name: str) -> str:
    suffix = PurePath(file_name).suffix
    return file_name[: -len(suffix)] if suffix else file_name


def _truncate(text: str, limit: int = 120) -> str:
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else collapsed[:limit] + "…"


def _failure_hint(error: Exception) -> str:
    """按异常类型输出外部依赖故障的定位提示。"""
    if isinstance(error, RuntimeError):
        return (
            "  提示: 如为 MinerU 任务失败，请检查容器日志确认模型是否完整，"
            "例如: docker logs bid-agent-mineru-1 --tail 50"
        )
    if isinstance(error, ValueError):
        return (
            "  提示: LLM 返回了无法解析的响应。若每次重试都失败，"
            "请检查 DeepSeek 模型/端点是否稳定支持 json_object 输出"
        )
    return f"  提示: 外部依赖异常（{type(error).__name__}），请检查相关服务状态"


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
    """按扩展名返回上传媒体类型，与上传校验规则一致。"""
    suffix = document_path.suffix.lower()
    if suffix not in SUPPORTED_DOCUMENT_EXTENSIONS:
        pytest.fail(f"测试文档必须是 .pdf 或 .docx: {document_path}")
    return PDF_MEDIA_TYPE if suffix == PDF_FILE_EXTENSION else DOCX_MEDIA_TYPE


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
