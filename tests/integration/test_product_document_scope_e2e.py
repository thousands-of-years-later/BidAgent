"""产品文档单产品/多型号判定的端到端测试。

上传真实 PDF 或 DOCX，在进程内执行完整判定流水线，并把解析出的产品
名称/型号打印到控制台，便于人工核对。

PDF 与 DOCX 是两个独立测试（test_upload_pdf_and_print_parsed_products /
test_upload_docx_and_print_parsed_products），各自读取格式专用环境变量，
按文档格式使用不同的解析器与证据窗口：
- PDF：MinerU 解析，增量物理页窗口（标题 → 第1–10页 → 第11–20页）；
- DOCX：本地 python-docx 与 OOXML 解析器，标题结构窗口
  （标题 → 目录+标题1–10 → 标题11–20 → 标题21–30），不依赖 MinerU 的
  Office 后端。

运行前提（与 doc/产品文档型号判定.md 一致）：
- PostgreSQL、MinIO、MinerU 已启动，数据库迁移已执行；
- .env 中配置了 DEEPSEEK_API_KEY；
- 请先停止 product_scope_worker，本测试在进程内直接执行流水线，
  避免与 Worker 争抢同一分析任务。

用法（每个测试在未设置对应环境变量时自动跳过）：
    $env:RUN_INTEGRATION_TESTS=1
    $env:PRODUCT_SCOPE_TEST_PDF="D:\\docs\\ECG-1200.pdf"    # 仅 PDF 测试
    $env:PRODUCT_SCOPE_TEST_DOCX="D:\\docs\\ECG-1200.docx"  # 仅 DOCX 测试
    .\\.venv\\Scripts\\python.exe -m pytest tests/integration/test_product_document_scope_e2e.py -s -v

注意：
- 旧通用变量 PRODUCT_SCOPE_TEST_DOCUMENT 仍作为回退使用：两个测试都会
  检查它，但只接受扩展名匹配的文档（一个通用变量只触发其中一个测试）。
- 同时设置 PDF 与 DOCX 变量时，两个测试会依次执行。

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
    FIRST_ANALYSIS_PAGE_NUMBER,
    FIRST_STRUCTURE_TITLE_LIMIT,
    FIRST_STRUCTURE_TITLE_NUMBER,
    RunProductScopeAnalysisHandler,
    SECOND_ANALYSIS_PAGE_LIMIT,
    SECOND_ANALYSIS_PAGE_NUMBER,
    SECOND_STRUCTURE_TITLE_LIMIT,
    SECOND_STRUCTURE_TITLE_NUMBER,
    StartProductScopeAnalysisHandler,
    THIRD_STRUCTURE_TITLE_LIMIT,
    THIRD_STRUCTURE_TITLE_NUMBER,
)
from app.application.ingest_document import (
    UploadProductDocumentCommand,
    UploadProductDocumentHandler,
)
from app.application.ports.document_parser import DocumentParser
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
PDF_PATH_ENVIRONMENT_VARIABLE = "PRODUCT_SCOPE_TEST_PDF"
DOCX_PATH_ENVIRONMENT_VARIABLE = "PRODUCT_SCOPE_TEST_DOCX"
GENERIC_DOCUMENT_PATH_ENVIRONMENT_VARIABLE = "PRODUCT_SCOPE_TEST_DOCUMENT"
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
# 与 ScopeEvidenceBuilder 的增量窗口规则保持一致，用于重建实际发送给 LLM
# 的候选集。阶段名称表示累计覆盖范围，不表示本次请求重复发送了此前窗口。
PAGE_WINDOW_BY_STAGE = {
    ProductScopeAnalysisStage.FIRST_10_PAGES: (
        FIRST_ANALYSIS_PAGE_NUMBER,
        FIRST_ANALYSIS_PAGE_LIMIT,
    ),
    ProductScopeAnalysisStage.FIRST_20_PAGES: (
        SECOND_ANALYSIS_PAGE_NUMBER,
        SECOND_ANALYSIS_PAGE_LIMIT,
    ),
}
STRUCTURE_TITLE_WINDOW_BY_STAGE = {
    ProductScopeAnalysisStage.FIRST_10_STRUCTURE_UNITS: (
        FIRST_STRUCTURE_TITLE_NUMBER,
        FIRST_STRUCTURE_TITLE_LIMIT,
        True,
    ),
    ProductScopeAnalysisStage.FIRST_20_STRUCTURE_UNITS: (
        SECOND_STRUCTURE_TITLE_NUMBER,
        SECOND_STRUCTURE_TITLE_LIMIT,
        False,
    ),
    ProductScopeAnalysisStage.FIRST_30_STRUCTURE_UNITS: (
        THIRD_STRUCTURE_TITLE_NUMBER,
        THIRD_STRUCTURE_TITLE_LIMIT,
        False,
    ),
}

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
    """PDF 与 DOCX 分开执行完整判定流水线，在控制台输出解析结果。"""

    def test_upload_pdf_and_print_parsed_products(self) -> None:
        """PDF 端到端：标题 → 第1–10页 → 第11–20页的增量窗口。"""
        document_path = _document_path_for_extension(PDF_FILE_EXTENSION)
        if document_path is None:
            pytest.skip("Set PRODUCT_SCOPE_TEST_PDF to a real PDF path")
        settings = get_settings()
        if settings.deepseek_api_key is None:
            pytest.skip("DEEPSEEK_API_KEY is not configured in .env")
        asyncio.run(_run_pdf_e2e(document_path, settings))

    def test_upload_docx_and_print_parsed_products(self) -> None:
        """DOCX 端到端：目录+标题1–10 → 标题11–20 → 标题21–30。"""
        document_path = _document_path_for_extension(DOCX_FILE_EXTENSION)
        if document_path is None:
            pytest.skip("Set PRODUCT_SCOPE_TEST_DOCX to a real DOCX path")
        settings = get_settings()
        if settings.deepseek_api_key is None:
            pytest.skip("DEEPSEEK_API_KEY is not configured in .env")
        asyncio.run(_run_docx_e2e(document_path, settings))


async def _run_pdf_e2e(document_path: Path, settings: Settings) -> None:
    """按 PDF 流水线执行：只构建 MinerU 解析器，不接触 DOCX 解析。"""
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
    await _run_analysis(
        document_path=document_path,
        media_type=PDF_MEDIA_TYPE,
        settings=settings,
        parser=parser,
        pipeline_description="标题 → 第1–10页 → 第11–20页",
        requires_mineru=True,
        page_label="解析页数",
    )


async def _run_docx_e2e(document_path: Path, settings: Settings) -> None:
    """按 DOCX 流水线执行：只构建本地 OOXML 解析器，不依赖 MinerU。"""
    parser = DocxDocumentParser(storage=build_minio_object_storage(settings))
    await _run_analysis(
        document_path=document_path,
        media_type=DOCX_MEDIA_TYPE,
        settings=settings,
        parser=parser,
        pipeline_description="标题 → 目录+标题1–10 → 标题11–20 → 标题21–30",
        requires_mineru=False,
        page_label=None,
    )


async def _run_analysis(
    *,
    document_path: Path,
    media_type: str,
    settings: Settings,
    parser: DocumentParser,
    pipeline_description: str,
    requires_mineru: bool,
    page_label: str | None,
) -> None:
    """上传、创建任务、执行流水线并打印最终产品结论。"""
    session_factory = get_session_factory()
    storage = build_minio_object_storage(settings)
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

    _print_header(document_path, requires_mineru)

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
    _print(f"开始执行判定流水线（{pipeline_description}），正在解析并调用 LLM…")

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
    _print_result(result, elapsed_seconds, page_label)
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


def _print_result(
    result: ProductScopeAnalysis,
    elapsed_seconds: float,
    page_label: str | None,
) -> None:
    _print_separator()
    _print("判定结果")
    _print(f"  状态: {result.status.value}")
    _print(f"  机器结论: {result.machine_decision.value}")
    _print(f"  最终结论: {result.final_decision.value}")
    _print(
        "  来源阶段: "
        f"{result.source_stage.value if result.source_stage is not None else '-'}"
    )
    if page_label is not None:
        # DOCX 不统计物理页数（page_label=None），由解析统计给出结构单元数。
        _print(
            f"  {page_label}: {result.page_count if result.page_count is not None else '-'}"
        )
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
        for block_type, _text, _physical_page, _document_order in block_texts.values():
            distribution[block_type] = distribution.get(block_type, 0) + 1
        physical_pages = {
            physical_page
            for _, _, physical_page, _document_order in block_texts.values()
            if physical_page is not None
        }
        if physical_pages:
            location = f"{len(physical_pages)} 页"
        else:
            # DOCX 无物理页，按结构单元（document_order）统计。
            structural_units = {
                document_order
                for _, _, _physical_page, document_order in block_texts.values()
            }
            location = f"{len(structural_units)} 个结构单元"
        _print(
            f"  解析统计: {location}, "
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
    """按 ScopeEvidenceBuilder 的增量窗口规则重建发送给 LLM 的候选集。

    PDF 候选 = 本阶段页区间内的全部 TITLE/INDEX 块；
    DOCX 候选 = 首阶段的全部 INDEX 块加标题 1–10，后续阶段仅提交新增标题。
    """
    page_window = PAGE_WINDOW_BY_STAGE.get(stage)
    if page_window is not None:
        first_page_number, last_page_number = page_window
        return [
            block_id
            for block_id, (block_type, _text, physical_page, _document_order) in block_texts.items()
            if block_type in {"TITLE", "INDEX"}
            and physical_page is not None
            and first_page_number <= physical_page <= last_page_number
        ]

    title_window = STRUCTURE_TITLE_WINDOW_BY_STAGE.get(stage)
    if title_window is None:
        return []
    first_title_number, last_title_number, include_indexes = title_window
    candidate_ids: list[str] = []
    title_count = 0
    for block_id, (block_type, _text, _physical_page, _document_order) in block_texts.items():
        if block_type == "INDEX" and include_indexes:
            candidate_ids.append(block_id)
        elif block_type == "TITLE":
            title_count += 1
            if first_title_number <= title_count <= last_title_number:
                candidate_ids.append(block_id)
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


def _document_path_for_extension(extension: str) -> Path | None:
    """按扩展名挑选测试文档：格式专用变量优先，通用变量仅接受扩展名匹配的文档。"""
    format_variable = (
        PDF_PATH_ENVIRONMENT_VARIABLE
        if extension == PDF_FILE_EXTENSION
        else DOCX_PATH_ENVIRONMENT_VARIABLE
    )
    for environment_variable in (
        format_variable,
        GENERIC_DOCUMENT_PATH_ENVIRONMENT_VARIABLE,
    ):
        value = os.getenv(environment_variable)
        if not value:
            continue
        document_path = Path(value)
        if not document_path.is_file():
            pytest.fail(f"测试文档不存在: {document_path}")
        if document_path.suffix.lower() != extension:
            if environment_variable == format_variable:
                pytest.fail(
                    f"{format_variable} 必须指向 {extension} 文档: {document_path}"
                )
            continue  # 通用变量扩展名不匹配时交给另一个格式的测试处理
        return document_path
    return None


def _print_header(document_path: Path, requires_mineru: bool) -> None:
    _print_separator()
    _print("产品文档型号判定 · 端到端测试")
    _print(f"  文档: {document_path}")
    if requires_mineru:
        _print("  请确认 PostgreSQL/MinIO/MinerU 已启动且 product_scope_worker 未运行")
    else:
        _print(
            "  请确认 PostgreSQL/MinIO 已启动且 product_scope_worker 未运行"
            "（DOCX 本地解析，无需 MinerU）"
        )
    _print_separator()


def _print_separator() -> None:
    _print("=" * 60)


def _print(text: str) -> None:
    print(text, flush=True)
