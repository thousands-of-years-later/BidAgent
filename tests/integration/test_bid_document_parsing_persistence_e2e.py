"""指定本地招标文件，验证从上传、解析、LLM 到设备事实入库的完整链路。

本测试直接复用生产应用用例和基础设施适配器，只把异步 Worker 的“领取任意
最早任务”替换成按本次测试任务 ID 定向领取，避免误处理共享数据库中的其他
业务任务。解析、目录识别、DeepSeek 调用、DocumentIR 持久化、设备事实构建
和 PostgreSQL 原子发布均执行生产代码。

运行前提：

- PostgreSQL、MinIO 已启动，数据库已升级到最新迁移；
- ``bid_document_section_worker`` 和 ``bid_device_library_worker`` 已停止；
- PDF 需要配置 ``MINERU_API_TOKEN``，PDF/DOCX 都需要 ``DEEPSEEK_API_KEY``；
  PDF 实际进入视觉兜底时还需要完整配置 ``VISION_BASE_URL``、
  ``VISION_API_KEY`` 和 ``VISION_MODEL``；
- 测试会创建唯一 MinIO 桶和唯一数据库文件名，验收后自动删除本次数据。

用法::

    $env:RUN_INTEGRATION_TESTS="1"
    $env:BID_DOCUMENT_E2E_TEST_DOCUMENT="D:\\docs\\招标文件.pdf"
    # 仅在确认招标正文允许展示于本地控制台时显式启用完整 LLM 输入输出。
    $env:BID_DOCUMENT_E2E_PRINT_LLM_INPUT="1"
    .\\.venv\\Scripts\\python.exe -m pytest `
        tests/integration/test_bid_document_parsing_persistence_e2e.py -s -v

可通过 ``BID_DOCUMENT_E2E_TIMEOUT_SECONDS`` 覆盖默认 1800 秒全流程上限。
控制台输出的是生产适配器完成 JSON、Pydantic 和来源白名单校验后的结构化
结果。视觉分支只输出调用用途、图片数量和已校验位置，不输出图片、Base64 或
原始响应。完整文本 LLM system/user message 只有在显式启用诊断开关时输出；
任何模式都不输出 API Key、Authorization、响应思考内容或请求头。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import TypeVar
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy import delete, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import Headers, UploadFile

from app.agents.bid_device_library_output_schemas import (
    DeviceLineIdentificationOutput,
    SegmentFactExtractionOutput,
    TableCrossReferenceOutput,
    TableDeviceCellIdentificationOutput,
    TableDeviceNameExtractionOutput,
    TableHeaderAssessmentOutput,
)
from app.agents.bid_document_section_output_schemas import (
    BidDocumentSectionSelectionOutput,
)
from app.agents.bid_document_section_prompts import (
    BID_DOCUMENT_SECTION_SYSTEM_PROMPT,
    build_bid_document_section_user_prompt,
)
from app.application.classify_bid_document_section import (
    BidDocumentSectionExecutionError,
    RunBidDocumentSectionAnalysisHandler,
)
from app.application.extract_bid_device_library import (
    BidDeviceLibraryExecutionError,
    RunBidDeviceLibraryExtractionHandler,
)
from app.application.ingest_bid_document import (
    UploadBidDocumentCommand,
    UploadBidDocumentHandler,
    UploadBidDocumentResult,
)
from app.application.ports.bid_device_library_llm import (
    BidDeviceLibraryLLM,
    BidDeviceLLMOutputTruncatedError,
    BidDevicePromptSource,
)
from app.application.ports.bid_table_vision import BidTableVision
from app.application.ports.bid_device_extraction_observer import (
    BidDeviceExtractionStage,
    BidDeviceExtractionStageEvent,
)
from app.application.ports.bid_document_section_selector import (
    BidDocumentSectionSelector,
)
from app.application.ports.document_parser import (
    DocumentParser,
    ParsableDocument,
    ParsedDocumentArtifacts,
)
from app.business.bid_parsing.tender_device_library import (
    TenderCandidateLine,
    TenderTableCell,
    TenderTableGrid,
)
from app.domain.bid_device_library import (
    BidDeviceLibraryExtraction,
    BidDeviceLibraryStatus,
    TenderDevice,
    TenderDeviceFact,
)
from app.domain.bid_document import BidDocumentType
from app.domain.bid_document_section import (
    BidDocumentSectionAnalysis,
    BidDocumentSectionAnalysisStatus,
    TenderTopLevelSection,
)
from app.domain.ori_document import DocumentFormat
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
from app.infrastructure.db.repositories.bid_document_repository import (
    SqlAlchemyBidDocumentRepository,
)
from app.infrastructure.db.repositories.bid_document_section_repository import (
    SqlAlchemyBidDocumentSectionAnalysisRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.deepseek_bid_device_library import (
    DeepSeekBidDeviceLibraryLLM,
)
from app.infrastructure.llm.openai_bid_table_vision import (
    OpenAICompatibleBidTableVision,
)
from app.infrastructure.llm.deepseek_bid_document_section_selector import (
    DeepSeekBidDocumentSectionSelector,
)
from app.infrastructure.parsing.docx_document_parser import DocxDocumentParser
from app.infrastructure.parsing.local_docx_tender_directory_fallback import (
    LocalDocxTenderDirectoryFallback,
)
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_parser import MinerUDocumentParser
from app.infrastructure.parsing.pdfium_table_renderer import (
    PdfiumTenderTableRenderer,
)
from app.infrastructure.parsing.tender_typography import (
    FormatRoutingTenderTypographyExtractor,
)
from app.infrastructure.storage.bid_document_artifact_reader import (
    MinioBidDocumentArtifactReader,
)
from app.infrastructure.storage.minio_factory import build_minio_object_storage
from app.infrastructure.storage.minio_storage import MinioObjectStorage
from app.infrastructure.tasks.bid_document_section_worker import (
    BID_SECTION_ARTIFACT_PREFIX,
)
from app.shared.config import Settings, get_settings
from app.shared.constants import (
    DOCX_FILE_EXTENSION,
    DOCX_MEDIA_TYPE,
    MAX_BID_DEVICE_API_PAGE_SIZE,
    MAX_FILE_NAME_LENGTH,
    PDF_FILE_EXTENSION,
    PDF_MEDIA_TYPE,
)


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
DOCUMENT_PATH_ENVIRONMENT_VARIABLE = "BID_DOCUMENT_E2E_TEST_DOCUMENT"
TIMEOUT_ENVIRONMENT_VARIABLE = "BID_DOCUMENT_E2E_TIMEOUT_SECONDS"
PRINT_LLM_INPUT_ENVIRONMENT_VARIABLE = "BID_DOCUMENT_E2E_PRINT_LLM_INPUT"
ENABLED_ENVIRONMENT_VALUE = "1"
DEFAULT_PIPELINE_TIMEOUT_SECONDS = 30 * 60
STATUS_POLL_INTERVAL_SECONDS = 0.5
TEST_BUCKET_PREFIX = "bid-e2e"
TEST_FILE_PREFIX = "bid-e2e"
TEST_WORKER_PREFIX = "bid-e2e-worker"
OUTPUT_SEPARATOR_CHARACTER = "="
OUTPUT_SEPARATOR_WIDTH = 72
MAX_DIAGNOSTIC_EXCEPTION_MESSAGE_CHARACTERS = 500
MAX_INVALID_LLM_OUTPUT_CHARACTERS = 20_000
FACT_SOURCE_FIDELITY_ERROR_MESSAGES = frozenset(
    {
        "fact source is outside the input whitelist",
        "fact key/value must occur in cited source text",
        "fact statement must occur in cited source text",
    }
)
REQUIRED_ALEMBIC_REVISION = "20260824_25"
REQUIRED_DATABASE_TABLES = frozenset(
    {
        "bid_documents",
        "bid_document_section_analyses",
        "bid_device_library_extractions",
        "bid_tender_devices",
        "bid_tender_device_facts",
    }
)
ALEMBIC_VERSION_SQL = text("SELECT version_num FROM alembic_version")
TABLE_REGISTRATION_SQL = text("SELECT to_regclass(:table_name)")
MEDIA_TYPE_BY_FORMAT = {
    DocumentFormat.PDF: PDF_MEDIA_TYPE,
    DocumentFormat.DOCX: DOCX_MEDIA_TYPE,
}
FORMAT_BY_EXTENSION = {
    PDF_FILE_EXTENSION: DocumentFormat.PDF,
    DOCX_FILE_EXTENSION: DocumentFormat.DOCX,
}
SECTION_TERMINAL_STATUSES = frozenset(
    {
        BidDocumentSectionAnalysisStatus.COMPLETED,
        BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW,
        BidDocumentSectionAnalysisStatus.FAILED,
    }
)
DEVICE_TERMINAL_STATUSES = frozenset(
    {
        BidDeviceLibraryStatus.COMPLETED,
        BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
        BidDeviceLibraryStatus.FAILED,
    }
)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) != "1",
        reason="Set RUN_INTEGRATION_TESTS=1 for the real bid pipeline test.",
    ),
]


OutputModel = TypeVar("OutputModel", bound=BaseModel)


class _LlmOperation(StrEnum):
    """控制台展示使用的 LLM 操作名称，避免散落字符串。"""

    SECTION_SELECTION = "章节选择"
    DEVICE_LINE_IDENTIFICATION = "设备行识别"
    SEGMENT_FACT_EXTRACTION = "设备区间事实提取"
    TABLE_HEADER_ASSESSMENT = "表头参数判断"
    TABLE_CROSS_REFERENCE = "表格交叉引用判断"
    TABLE_DEVICE_NAME_IDENTIFICATION = "设备名称关键词格识别"
    TABLE_FACT_EXTRACTION = "指定设备表格事实提取"


class _ConsoleTracingParser:
    """在真实解析器外输出解析阶段，不替换任何解析行为。"""

    def __init__(self, delegate: DocumentParser) -> None:
        self._delegate = delegate

    async def parse(self, document: ParsableDocument) -> ParsedDocumentArtifacts:
        parser_name = (
            "MinerUDocumentParser"
            if document.file_format is DocumentFormat.PDF
            else "DocxDocumentParser"
        )
        _print_separator()
        _print("文档解析")
        _print(f"  解析器: {parser_name}")
        _print(f"  格式: {document.file_format.value}")
        _print("  状态: 开始")
        artifacts = await self._delegate.parse(document)
        _print("  状态: 完成")
        _print(f"  页/结构单元数: {artifacts.document_ir.page_count}")
        _print(f"  middle_json_object_key: {artifacts.middle_json_object_key or '-'}")
        _print(
            "  content_list_object_key: "
            f"{artifacts.content_list_object_key or '-'}"
        )
        _print(f"  document_ir_object_key: {artifacts.document_ir_object_key}")
        return artifacts


class _ConsoleTracingSectionSelector:
    """打印发送候选和经过生产白名单校验的章节 LLM 输出。"""

    def __init__(self, delegate: BidDocumentSectionSelector) -> None:
        self._delegate = delegate
        self._call_count = 0

    @property
    def model_name(self) -> str:
        return self._delegate.model_name

    async def select_section(
        self,
        sections: tuple[TenderTopLevelSection, ...],
    ) -> BidDocumentSectionSelectionOutput:
        self._call_count += 1
        _print_separator()
        _print(
            f"LLM 调用 {_LlmOperation.SECTION_SELECTION.value} "
            f"#{self._call_count}"
        )
        _print(f"  候选数量: {len(sections)}")
        for section in sections:
            _print(f"  - {section.identifier} {section.title}")
        _print_llm_input_messages(
            output_schema=BidDocumentSectionSelectionOutput,
            system_prompt=BID_DOCUMENT_SECTION_SYSTEM_PROMPT,
            user_prompt=build_bid_document_section_user_prompt(sections),
        )
        try:
            output = await self._delegate.select_section(sections)
        except Exception as error:
            _print(f"  调用失败: {type(error).__name__}: {error}")
            raise
        _print("  已校验 LLM 输出:")
        _print_json(output)
        return output


class _ConsoleDiagnosticDeepSeekBidDeviceLibraryLLM(
    DeepSeekBidDeviceLibraryLLM
):
    """保持生产行为，并为结构或来源忠实度失败补充测试控制台诊断。"""

    _last_structurally_valid_message_content: str | None = None

    async def _request(
        self,
        system_prompt: str,
        user_prompt: str,
        output_type: type[OutputModel],
    ) -> OutputModel:
        """在生产请求前按显式开关输出本次实际 message content。"""
        # 直接接收生产适配器即将序列化的两个字符串，避免测试重新拼装设备提示词
        # 而与真实请求漂移；只展示 message content，不接触请求头或密钥。
        _print_llm_input_messages(
            output_schema=output_type,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
        return await super()._request(system_prompt, user_prompt, output_type)

    def _parse(
        self,
        response: httpx.Response,
        output_type: type[OutputModel],
    ) -> OutputModel:
        self._last_structurally_valid_message_content = None
        try:
            output = DeepSeekBidDeviceLibraryLLM._parse(response, output_type)
        except BidDeviceLLMOutputTruncatedError:
            # 输出截断是应用层可以通过完整来源行缩批恢复的受控信号，不属于最终契约
            # 失败；也无需把可能很长的残缺正文再次输出到控制台。
            _print_separator()
            _print("LLM 输出达到长度上限")
            _print("  状态: 将由应用层缩小事实批次后继续")
            raise
        except ValueError:
            _print_invalid_llm_contract(response, output_type)
            raise
        # 生产结构校验已证明信封和 message.content 类型合法；这里只缓存同一响应的
        # 原始模型文本，供随后来源忠实度校验失败时输出，不参与任何业务判断。
        self._last_structurally_valid_message_content = _message_content(response)
        return output

    async def extract_segment_facts(
        self,
        device_name: str,
        items: tuple[BidDevicePromptSource, ...],
    ) -> SegmentFactExtractionOutput:
        self._last_structurally_valid_message_content = None
        try:
            return await super().extract_segment_facts(device_name, items)
        except ValueError as error:
            self._print_source_fidelity_failure(error)
            raise

    async def extract_table_facts(
        self,
        device_name: str,
        grid: TenderTableGrid,
    ) -> SegmentFactExtractionOutput:
        self._last_structurally_valid_message_content = None
        try:
            return await super().extract_table_facts(device_name, grid)
        except ValueError as error:
            self._print_source_fidelity_failure(error)
            raise

    def _print_source_fidelity_failure(self, error: ValueError) -> None:
        """只对已识别的事实来源错误展示本次模型文本，避免误用上次响应。"""
        content = self._last_structurally_valid_message_content
        if str(error) not in FACT_SOURCE_FIDELITY_ERROR_MESSAGES or content is None:
            return
        _print_separator()
        _print("通过结构校验但未通过来源忠实度的 LLM 输出")
        _print(f"  来源校验错误: {type(error).__name__}: {error}")
        _print("  原始 message.content:")
        _print(_limited_invalid_llm_output(content))


class _ConsoleTracingDeviceLibraryLLM:
    """委托真实设备库 LLM，并逐次打印已通过严格契约校验的输出。"""

    def __init__(self, delegate: BidDeviceLibraryLLM) -> None:
        self._delegate = delegate
        self._call_counts = {operation: 0 for operation in _LlmOperation}
        self._last_operation: _LlmOperation | None = None
        self._last_call_number: int | None = None

    @property
    def model_name(self) -> str:
        return self._delegate.model_name

    @property
    def last_operation_description(self) -> str:
        """返回最后开始的调用位置，供通用应用异常包装后的诊断使用。"""
        if self._last_operation is None or self._last_call_number is None:
            return "尚未调用设备库 LLM"
        return f"{self._last_operation.value} #{self._last_call_number}"

    async def identify_device_lines(
        self,
        lines: tuple[TenderCandidateLine, ...],
    ) -> DeviceLineIdentificationOutput:
        return await self._trace(
            _LlmOperation.DEVICE_LINE_IDENTIFICATION,
            self._delegate.identify_device_lines(lines),
            f"输入候选行: {len(lines)}",
        )

    async def extract_segment_facts(
        self,
        device_name: str,
        items: tuple[BidDevicePromptSource, ...],
    ) -> SegmentFactExtractionOutput:
        return await self._trace(
            _LlmOperation.SEGMENT_FACT_EXTRACTION,
            self._delegate.extract_segment_facts(device_name, items),
            f"设备: {device_name}；输入来源: {len(items)}",
        )

    async def classify_table_header(
        self,
        grid: TenderTableGrid,
    ) -> TableHeaderAssessmentOutput:
        return await self._trace(
            _LlmOperation.TABLE_HEADER_ASSESSMENT,
            self._delegate.classify_table_header(grid),
            f"表格逻辑行: {len(grid.rows)}",
        )

    async def detect_cross_reference(
        self,
        cells: tuple[TenderTableCell, ...],
    ) -> TableCrossReferenceOutput:
        return await self._trace(
            _LlmOperation.TABLE_CROSS_REFERENCE,
            self._delegate.detect_cross_reference(cells),
            f"输入单元格: {len(cells)}",
        )

    async def identify_table_device_names(
        self,
        grid: TenderTableGrid,
    ) -> TableDeviceNameExtractionOutput:
        return await self._trace(
            _LlmOperation.TABLE_DEVICE_NAME_IDENTIFICATION,
            self._delegate.identify_table_device_names(grid),
            f"表格逻辑行: {len(grid.rows)}",
        )

    async def identify_table_device_name_cells(
        self,
        cells: tuple[TenderTableCell, ...],
    ) -> TableDeviceCellIdentificationOutput:
        return await self._trace(
            _LlmOperation.TABLE_DEVICE_NAME_IDENTIFICATION,
            self._delegate.identify_table_device_name_cells(cells),
            f"关键词证据格: {len(cells)}",
        )

    async def extract_table_facts(
        self,
        device_name: str,
        grid: TenderTableGrid,
    ) -> SegmentFactExtractionOutput:
        return await self._trace(
            _LlmOperation.TABLE_FACT_EXTRACTION,
            self._delegate.extract_table_facts(device_name, grid),
            f"设备: {device_name}；表格逻辑行: {len(grid.rows)}",
        )

    async def _trace(
        self,
        operation: _LlmOperation,
        request: Awaitable[OutputModel],
        input_summary: str,
    ) -> OutputModel:
        self._call_counts[operation] += 1
        call_number = self._call_counts[operation]
        self._last_operation = operation
        self._last_call_number = call_number
        _print_separator()
        _print(f"LLM 调用 {operation.value} #{call_number}")
        _print(f"  {input_summary}")
        try:
            output = await request
        except BidDeviceLLMOutputTruncatedError:
            _print("  输出达到上限: 保持完整来源行并缩小批次继续")
            raise
        except Exception as error:
            _print(f"  调用失败: {type(error).__name__}: {error}")
            raise
        _print("  已校验 LLM 输出:")
        _print_json(output)
        return output


class _ConsoleTracingBidTableVision:
    """只展示视觉调用用途、图片数及已校验结构，不输出图片或原始响应。"""

    def __init__(self, delegate: BidTableVision | None) -> None:
        self._delegate = delegate
        self._call_count = 0

    @property
    def model_name(self) -> str:
        return self._delegate.model_name if self._delegate is not None else "未配置"

    async def identify_device_names(self, pdf_stream, table_group):
        self._call_count += 1
        _print_separator()
        _print(f"视觉调用 表格设备名识别 #{self._call_count}")
        _print("  用途: 仅识别设备原文名及表格块/局部行位置")
        _print(f"  图片数量: {len(table_group.fragments)}")
        if self._delegate is None:
            raise RuntimeError(
                "视觉分支被触发时必须配置 VISION_BASE_URL、VISION_API_KEY、VISION_MODEL"
            )
        output = await self._delegate.identify_device_names(pdf_stream, table_group)
        _print("  已校验视觉结构结果:")
        _print_json(output)
        return output


class _ConsoleBidDeviceExtractionStageObserver:
    """展示受限阶段元数据，使零候选和表格兜底也能在控制台中被观察。"""

    def observe(self, event: BidDeviceExtractionStageEvent) -> None:
        _print_separator()
        if event.stage is BidDeviceExtractionStage.SECTION_BODY_LOCATED:
            _print("设备参数章节正文定位")
            _print(f"  起始页: {event.start_page_number}")
            _print(f"  结束边界页: {event.end_page_number}")
            _print(
                "  起始边界来源: "
                f"{event.start_source_kind.value if event.start_source_kind else '-'}"
            )
            _print(
                "  结束边界来源: "
                f"{event.end_source_kind.value if event.end_source_kind else '-'}"
            )
            return
        if event.stage is BidDeviceExtractionStage.SECTION_BOUNDARY_UNRESOLVED:
            _print("设备参数章节正文定位失败")
            _print("  复核码: SECTION_BOUNDARY_UNRESOLVED")
            return
        if event.stage is BidDeviceExtractionStage.ANNEX_CANDIDATES_EXTRACTED:
            _print("附表候选提取")
            _print(f"  候选行数量: {event.candidate_count}")
            return
        if event.stage is BidDeviceExtractionStage.HEADING_CANDIDATES_EXTRACTED:
            _print("TITLE/粗体候选提取")
            _print(f"  候选行数量: {event.candidate_count}")
            return
        _print("设备参数解析分支")
        _print(f"  分支: {event.branch.value if event.branch else '-'}")
        _print(
            "  入库路径: "
            f"{event.extraction_path.value if event.extraction_path else '-'}"
        )
        _print(f"  章节内表格数量: {event.table_count}")


class TestBidDocumentParsingPersistenceE2E:
    """从指定文件执行招标章节及设备事实入库全流程。"""

    def test_parse_specified_tender_and_persist_device_facts(self) -> None:
        document_path = _required_document_path()
        settings = get_settings()
        _validate_remote_configuration(settings, document_path)
        asyncio.run(_run_pipeline(document_path, settings))


async def _run_pipeline(document_path: Path, settings: Settings) -> None:
    """在唯一测试桶中运行完整流水线，并在 finally 精确清理本次数据。"""
    run_id = uuid4().hex
    bucket_name = f"{TEST_BUCKET_PREFIX}-{run_id[:16]}"
    test_file_name = _test_file_name(document_path, run_id)
    test_settings = settings.model_copy(update={"minio_bucket_name": bucket_name})
    storage = build_minio_object_storage(test_settings)
    session_factory = get_session_factory()
    document_id: UUID | None = None

    await _require_database_schema(session_factory)
    _print_header(document_path, test_file_name, bucket_name, run_id)
    try:
        async with asyncio.timeout(_pipeline_timeout_seconds()):
            uploaded = await _upload_document(
                document_path=document_path,
                test_file_name=test_file_name,
                settings=test_settings,
                storage=storage,
                session_factory=session_factory,
            )
            document_id = uploaded.document.id
            section = uploaded.section_analysis
            extraction = uploaded.device_library_analysis
            if section is None or extraction is None:
                raise AssertionError("TENDER_DOCUMENT 未创建章节任务或设备库任务")

            _print_upload_result(uploaded, bucket_name)
            worker_id = f"{TEST_WORKER_PREFIX}-{run_id}"
            await _claim_section_for_test(
                session_factory,
                section.id,
                worker_id,
                test_settings.bid_section_worker_lease_seconds,
            )
            section_result = await _run_section_analysis(
                settings=test_settings,
                storage=storage,
                session_factory=session_factory,
                section=section,
                file_format=uploaded.document.file_format,
            )
            await _verify_and_print_section_persistence(
                session_factory,
                document_id,
                section_result,
            )
            if section_result.status is not BidDocumentSectionAnalysisStatus.COMPLETED:
                pytest.fail(
                    "章节识别未得到唯一章节，设备事实流水线不能继续；"
                    f"持久化状态为 {section_result.status.value}"
                )

            claimed_extraction = await _claim_device_library_for_test(
                session_factory,
                extraction.id,
                worker_id,
                test_settings.bid_device_worker_lease_seconds,
            )
            device_result = await _run_device_library_extraction(
                settings=test_settings,
                storage=storage,
                session_factory=session_factory,
                extraction=claimed_extraction,
                worker_id=worker_id,
            )
            await _verify_and_print_device_persistence(
                session_factory,
                device_result,
            )
    except TimeoutError as error:
        raise AssertionError(
            f"招标文件全流程超过 {_pipeline_timeout_seconds():.0f} 秒"
        ) from error
    finally:
        _print_separator()
        _print("测试数据清理")
        if document_id is not None:
            await _delete_test_metadata(session_factory, document_id)
            _print(f"  PostgreSQL: 已删除 document_id={document_id} 的测试记录")
        await asyncio.to_thread(_delete_test_bucket, storage, bucket_name)
        _print(f"  MinIO: 已删除唯一测试桶 {bucket_name}")


async def _require_database_schema(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """在上传前检查完整纵向链路需要的迁移表，给出可执行修复提示。"""
    async with session_factory() as session:
        current_revision = await session.scalar(ALEMBIC_VERSION_SQL)
        missing_tables = []
        for table_name in sorted(REQUIRED_DATABASE_TABLES):
            registered_name = await session.scalar(
                TABLE_REGISTRATION_SQL,
                {"table_name": table_name},
            )
            if registered_name is None:
                missing_tables.append(table_name)
    if missing_tables:
        pytest.fail(
            "数据库迁移未就绪："
            f"current_revision={current_revision or 'NONE'}，"
            f"required_revision={REQUIRED_ALEMBIC_REVISION}，"
            f"missing_tables={missing_tables}。"
            "请先执行 .\\.venv\\Scripts\\python.exe -m alembic upgrade head"
        )


async def _upload_document(
    *,
    document_path: Path,
    test_file_name: str,
    settings: Settings,
    storage: MinioObjectStorage,
    session_factory: async_sessionmaker[AsyncSession],
) -> UploadBidDocumentResult:
    """通过生产上传用例持久化源文件、元数据和两级任务。"""
    file_format = FORMAT_BY_EXTENSION[document_path.suffix.lower()]
    async with session_factory() as session:
        handler = UploadBidDocumentHandler(
            repository=SqlAlchemyBidDocumentRepository(session),
            analysis_repository=SqlAlchemyBidDocumentSectionAnalysisRepository(
                session
            ),
            device_library_repository=SqlAlchemyBidDeviceLibraryRepository(session),
            object_storage=storage,
            max_upload_size_bytes=settings.bid_document_max_upload_size_bytes,
            upload_chunk_size_bytes=settings.bid_document_upload_chunk_size_bytes,
        )
        with document_path.open("rb") as source:
            upload_file = UploadFile(
                filename=test_file_name,
                file=source,
                headers=Headers(
                    {"content-type": MEDIA_TYPE_BY_FORMAT[file_format]}
                ),
            )
            result = await handler.execute(
                UploadBidDocumentCommand(
                    file=upload_file,
                    document_type=BidDocumentType.TENDER_DOCUMENT,
                )
            )
    if not result.created:
        raise AssertionError("唯一测试文件名意外命中既有文档")
    return result


async def _claim_section_for_test(
    session_factory: async_sessionmaker[AsyncSession],
    analysis_id: UUID,
    worker_id: str,
    lease_seconds: float,
) -> None:
    """按精确 ID 模拟章节 Worker 领取，禁止触碰任何其他排队任务。"""
    now = datetime.now(UTC)
    statement = (
        update(BidDocumentSectionAnalysisModel)
        .where(
            BidDocumentSectionAnalysisModel.id == analysis_id,
            BidDocumentSectionAnalysisModel.status
            == BidDocumentSectionAnalysisStatus.QUEUED.value,
            BidDocumentSectionAnalysisModel.lease_owner.is_(None),
        )
        .values(
            lease_owner=worker_id,
            lease_until=now + timedelta(seconds=lease_seconds),
            attempt_count=BidDocumentSectionAnalysisModel.attempt_count + 1,
            version=BidDocumentSectionAnalysisModel.version + 1,
            updated_at=now,
        )
        .returning(BidDocumentSectionAnalysisModel.id)
    )
    async with session_factory() as session:
        async with session.begin():
            claimed_id = await session.scalar(statement)
    if claimed_id != analysis_id:
        raise AssertionError(
            "章节任务未能定向领取；请停止 bid_document_section_worker 后重试"
        )
    _print(f"  章节任务已由测试定向领取: {analysis_id}")


async def _run_section_analysis(
    *,
    settings: Settings,
    storage: MinioObjectStorage,
    session_factory: async_sessionmaker[AsyncSession],
    section: BidDocumentSectionAnalysis,
    file_format: DocumentFormat,
) -> BidDocumentSectionAnalysis:
    """执行生产章节用例，并按 Worker 契约持久化受限失败信息。"""
    parser = _ConsoleTracingParser(
        _build_document_parser(settings, storage, file_format)
    )
    selector = _ConsoleTracingSectionSelector(_build_section_selector(settings))
    watcher = asyncio.create_task(
        _watch_section_status(session_factory, section.id)
    )
    try:
        async with session_factory() as session:
            repository = SqlAlchemyBidDocumentSectionAnalysisRepository(session)
            handler = RunBidDocumentSectionAnalysisHandler(
                SqlAlchemyBidDocumentRepository(session),
                repository,
                parser,
                selector,
                docx_directory_fallback=LocalDocxTenderDirectoryFallback(
                    storage=storage
                ),
            )
            try:
                return await handler.execute(section.id)
            except BidDocumentSectionExecutionError as error:
                await repository.mark_failed(
                    section.id,
                    error.stage,
                    error.error_code,
                )
                raise AssertionError(
                    "章节解析失败: "
                    f"stage={error.stage.value}, error_code={error.error_code}"
                ) from error
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


def _build_document_parser(
    settings: Settings,
    storage: MinioObjectStorage,
    file_format: DocumentFormat,
) -> DocumentParser:
    """根据刚入库文档格式构造与生产 Worker 参数一致的解析器。"""
    if file_format is DocumentFormat.DOCX:
        return DocxDocumentParser(
            storage=storage,
            artifact_prefix=BID_SECTION_ARTIFACT_PREFIX,
        )
    if settings.mineru_api_token is None:
        raise AssertionError("PDF 解析需要 MINERU_API_TOKEN")
    return MinerUDocumentParser(
        storage=storage,
        client=MinerUApiClient(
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
        ),
        artifact_prefix=BID_SECTION_ARTIFACT_PREFIX,
    )


def _build_section_selector(settings: Settings) -> DeepSeekBidDocumentSectionSelector:
    if settings.deepseek_api_key is None:
        raise AssertionError("章节选择需要 DEEPSEEK_API_KEY")
    return DeepSeekBidDocumentSectionSelector(
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.deepseek_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )


async def _claim_device_library_for_test(
    session_factory: async_sessionmaker[AsyncSession],
    extraction_id: UUID,
    worker_id: str,
    lease_seconds: float,
) -> BidDeviceLibraryExtraction:
    """按精确 ID 模拟设备 Worker 领取并返回真实 generation 快照。"""
    now = datetime.now(UTC)
    statement = (
        update(BidDeviceLibraryExtractionModel)
        .where(
            BidDeviceLibraryExtractionModel.id == extraction_id,
            BidDeviceLibraryExtractionModel.status
            == BidDeviceLibraryStatus.WAITING_FOR_SECTION.value,
            BidDeviceLibraryExtractionModel.lease_owner.is_(None),
        )
        .values(
            status=BidDeviceLibraryStatus.EXTRACTING.value,
            lease_owner=worker_id,
            lease_until=now + timedelta(seconds=lease_seconds),
            attempt_count=BidDeviceLibraryExtractionModel.attempt_count + 1,
            generation=BidDeviceLibraryExtractionModel.generation + 1,
            version=BidDeviceLibraryExtractionModel.version + 1,
            updated_at=now,
        )
        .returning(BidDeviceLibraryExtractionModel.id)
    )
    async with session_factory() as session:
        async with session.begin():
            claimed_id = await session.scalar(statement)
    if claimed_id != extraction_id:
        raise AssertionError(
            "设备库任务未能定向领取；请停止 bid_device_library_worker 后重试"
        )
    async with session_factory() as session:
        claimed = await SqlAlchemyBidDeviceLibraryRepository(session).get_by_id(
            extraction_id
        )
    if claimed is None or claimed.status is not BidDeviceLibraryStatus.EXTRACTING:
        raise AssertionError("设备库任务领取后快照丢失或状态异常")
    _print(f"  设备库任务已由测试定向领取: {extraction_id}")
    _print(f"  generation: {claimed.generation}")
    return claimed


async def _run_device_library_extraction(
    *,
    settings: Settings,
    storage: MinioObjectStorage,
    session_factory: async_sessionmaker[AsyncSession],
    extraction: BidDeviceLibraryExtraction,
    worker_id: str,
) -> BidDeviceLibraryExtraction:
    """执行真实设备库用例，并按 Worker 契约保存受限技术失败。"""
    llm = _ConsoleTracingDeviceLibraryLLM(_build_device_llm(settings))
    vision = _build_table_vision(settings)
    watcher = asyncio.create_task(
        _watch_device_status(session_factory, extraction.id)
    )
    try:
        async with session_factory() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session)
            handler = RunBidDeviceLibraryExtractionHandler(
                document_repository=SqlAlchemyBidDocumentRepository(session),
                section_repository=SqlAlchemyBidDocumentSectionAnalysisRepository(
                    session
                ),
                library_repository=repository,
                artifact_reader=MinioBidDocumentArtifactReader(
                    storage=storage,
                    spooled_memory_bytes=settings.bid_device_spooled_memory_bytes,
                    max_artifact_bytes=settings.bid_device_max_artifact_bytes,
                ),
                typography_extractor=FormatRoutingTenderTypographyExtractor(),
                llm=llm,
                vision=vision,
                prompt_batch_characters=settings.bid_device_prompt_batch_characters,
                fact_batch_max_fields=settings.bid_device_fact_batch_max_fields,
                stage_observer=_ConsoleBidDeviceExtractionStageObserver(),
            )
            try:
                return await handler.execute(
                    extraction.id,
                    worker_id=worker_id,
                    generation=extraction.generation,
                )
            except BidDeviceLibraryExecutionError as error:
                cause_summary = _immediate_cause_summary(error)
                _print_separator()
                _print("设备事实提取异常诊断")
                _print(f"  最后 LLM 操作: {llm.last_operation_description}")
                _print(f"  生产失败阶段: {error.stage.value}")
                _print(f"  生产错误码: {error.error_code}")
                _print(f"  直接原因: {cause_summary}")
                await repository.mark_failed(
                    extraction.id,
                    worker_id,
                    extraction.generation,
                    error.stage,
                    error.error_code,
                )
                raise AssertionError(
                    "设备事实提取失败: "
                    f"stage={error.stage.value}, error_code={error.error_code}, "
                    f"last_llm_operation={llm.last_operation_description}, "
                    f"cause={cause_summary}"
                ) from error
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


def _build_device_llm(settings: Settings) -> DeepSeekBidDeviceLibraryLLM:
    if settings.deepseek_api_key is None:
        raise AssertionError("设备事实提取需要 DEEPSEEK_API_KEY")
    return _ConsoleDiagnosticDeepSeekBidDeviceLibraryLLM(
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.bid_device_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )


def _build_table_vision(settings: Settings) -> _ConsoleTracingBidTableVision:
    """允许关键词路径无视觉配置运行；只有实际触发视觉时才报告缺少配置。"""
    if (
        settings.vision_base_url is None
        or settings.vision_api_key is None
        or settings.vision_model is None
    ):
        return _ConsoleTracingBidTableVision(None)
    return _ConsoleTracingBidTableVision(
        OpenAICompatibleBidTableVision(
            base_url=settings.vision_base_url,
            api_key=settings.vision_api_key,
            model=settings.vision_model,
            renderer=PdfiumTenderTableRenderer(
                render_dpi=settings.vision_render_dpi,
                max_image_bytes=settings.vision_max_image_bytes,
            ),
            timeout_seconds=settings.vision_timeout_seconds,
            max_retries=settings.vision_max_retries,
            retry_backoff_seconds=settings.vision_retry_backoff_seconds,
            max_output_tokens=settings.vision_max_output_tokens,
            max_images_per_request=settings.vision_max_images_per_request,
        )
    )


async def _verify_and_print_section_persistence(
    session_factory: async_sessionmaker[AsyncSession],
    document_id: UUID,
    result: BidDocumentSectionAnalysis,
) -> None:
    """从新会话回读章节和文档，证明页数、候选及产物键已经提交。"""
    async with session_factory() as session:
        section = await SqlAlchemyBidDocumentSectionAnalysisRepository(
            session
        ).get_by_id(result.id)
        document = await SqlAlchemyBidDocumentRepository(session).get_by_id(
            document_id
        )
    if section is None or document is None:
        raise AssertionError("章节结果或文档元数据未能从数据库回读")
    if section.document_ir_object_key is None:
        raise AssertionError("章节解析没有持久化 DocumentIR 对象键")
    if document.page_count != section.page_count:
        raise AssertionError("bid_documents 与章节任务的页数不一致")

    _print_separator()
    _print("章节数据库验收")
    _print(f"  status: {section.status.value}")
    _print(f"  page_count: {section.page_count}")
    _print(f"  selected_section_identifier: {section.selected_section_identifier or 'UNKNOWN'}")
    _print(f"  candidates: {len(section.candidates)}")
    for candidate in section.candidates:
        _print(f"  - {candidate.identifier} {candidate.title}")
    _print(f"  llm_model_name: {section.llm_model_name or '-'}")
    _print(f"  prompt_version: {section.prompt_version or '-'}")
    _print(f"  document_ir_object_key: {section.document_ir_object_key}")


async def _verify_and_print_device_persistence(
    session_factory: async_sessionmaker[AsyncSession],
    result: BidDeviceLibraryExtraction,
) -> None:
    """分页回读设备和事实，输出数据库最终可观察结果。"""
    async with session_factory() as session:
        repository = SqlAlchemyBidDeviceLibraryRepository(session)
        persisted = await repository.get_by_id(result.id)
        if persisted is None:
            raise AssertionError("设备库结果未能从数据库回读")
        if persisted.status not in {
            BidDeviceLibraryStatus.COMPLETED,
            BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
        }:
            raise AssertionError(
                f"设备库没有进入语义终态: {persisted.status.value}"
            )
        total_devices, devices = await _load_all_devices(repository, persisted.id)

        _print_separator()
        _print("设备事实数据库验收")
        _print(f"  status: {persisted.status.value}")
        _print(f"  extraction_path: {persisted.extraction_path.value}")
        _print(f"  partial: {persisted.partial}")
        _print(f"  llm_model_name: {persisted.llm_model_name or '-'}")
        _print(f"  review_issues: {list(persisted.review_issues)}")
        _print(f"  device_count: {total_devices}")
        for device in devices:
            _print(f"  设备 #{device.sequence_no}: {device.name}")
            _print(f"    device_id: {device.id}")
            _print(f"    source_refs: {_json_text(device.source_refs)}")
            total_facts, facts = await _load_all_facts(
                repository,
                persisted.id,
                device.id,
            )
            if total_facts != device.fact_count:
                raise AssertionError("设备事实计数与设备摘要不一致")
            for fact in facts:
                _print(
                    f"    事实 #{fact.sequence_no}: {fact.fact_text} "
                    f"[{fact.fact_status.value}]"
                )
                _print(f"      source_refs: {_json_text(fact.source_refs)}")


async def _load_all_devices(
    repository: SqlAlchemyBidDeviceLibraryRepository,
    extraction_id: UUID,
) -> tuple[int, tuple[TenderDevice, ...]]:
    offset = 0
    loaded: list[TenderDevice] = []
    total = 0
    while offset == 0 or offset < total:
        total, page = await repository.list_devices(
            extraction_id,
            offset,
            MAX_BID_DEVICE_API_PAGE_SIZE,
        )
        loaded.extend(page)
        if not page:
            break
        offset += len(page)
    if len(loaded) != total:
        raise AssertionError("设备分页回读数量不完整")
    return total, tuple(loaded)


async def _load_all_facts(
    repository: SqlAlchemyBidDeviceLibraryRepository,
    extraction_id: UUID,
    device_id: UUID,
) -> tuple[int, tuple[TenderDeviceFact, ...]]:
    offset = 0
    loaded: list[TenderDeviceFact] = []
    total = 0
    while offset == 0 or offset < total:
        total, page = await repository.list_facts(
            extraction_id,
            device_id,
            offset,
            MAX_BID_DEVICE_API_PAGE_SIZE,
        )
        loaded.extend(page)
        if not page:
            break
        offset += len(page)
    if len(loaded) != total:
        raise AssertionError("事实分页回读数量不完整")
    return total, tuple(loaded)


async def _watch_section_status(
    session_factory: async_sessionmaker[AsyncSession],
    analysis_id: UUID,
) -> None:
    last_status: BidDocumentSectionAnalysisStatus | None = None
    while True:
        async with session_factory() as session:
            current = await SqlAlchemyBidDocumentSectionAnalysisRepository(
                session
            ).get_by_id(analysis_id)
        status = current.status if current is not None else None
        if status is not None and status is not last_status:
            _print(f"  章节任务状态 → {status.value}")
            last_status = status
        if status in SECTION_TERMINAL_STATUSES:
            return
        await asyncio.sleep(STATUS_POLL_INTERVAL_SECONDS)


async def _watch_device_status(
    session_factory: async_sessionmaker[AsyncSession],
    extraction_id: UUID,
) -> None:
    last_status: BidDeviceLibraryStatus | None = None
    while True:
        async with session_factory() as session:
            current = await SqlAlchemyBidDeviceLibraryRepository(session).get_by_id(
                extraction_id
            )
        status = current.status if current is not None else None
        if status is not None and status is not last_status:
            _print(f"  设备库任务状态 → {status.value}")
            last_status = status
        if status in DEVICE_TERMINAL_STATUSES:
            return
        await asyncio.sleep(STATUS_POLL_INTERVAL_SECONDS)


async def _delete_test_metadata(
    session_factory: async_sessionmaker[AsyncSession],
    document_id: UUID,
) -> None:
    """严格按本次 UUID 逆依赖删除测试数据，不匹配任何业务文件名。"""
    async with session_factory() as session:
        async with session.begin():
            await session.execute(
                delete(BidDeviceLibraryExtractionModel).where(
                    BidDeviceLibraryExtractionModel.document_id == document_id
                )
            )
            await session.execute(
                delete(BidDocumentSectionAnalysisModel).where(
                    BidDocumentSectionAnalysisModel.document_id == document_id
                )
            )
            await session.execute(
                delete(BidDocumentModel).where(BidDocumentModel.id == document_id)
            )


def _delete_test_bucket(storage: MinioObjectStorage, bucket_name: str) -> None:
    """只删除本次随机桶；桶名由测试直接生成，不接受外部通配输入。"""
    client = storage._client  # noqa: SLF001 - 测试清理唯一随机桶。
    if not client.bucket_exists(bucket_name):
        return
    for object_info in client.list_objects(bucket_name, recursive=True):
        client.remove_object(bucket_name, object_info.object_name)
    client.remove_bucket(bucket_name)


def _required_document_path() -> Path:
    raw_path = os.getenv(DOCUMENT_PATH_ENVIRONMENT_VARIABLE)
    if not raw_path:
        pytest.skip(f"未设置 {DOCUMENT_PATH_ENVIRONMENT_VARIABLE}")
    document_path = Path(raw_path).expanduser().resolve()
    if not document_path.is_file():
        pytest.fail(f"招标文件不存在或不是普通文件: {document_path}")
    if document_path.suffix.lower() not in FORMAT_BY_EXTENSION:
        pytest.fail(f"招标文件只支持 PDF 或 DOCX: {document_path}")
    return document_path


def _validate_remote_configuration(settings: Settings, document_path: Path) -> None:
    if settings.deepseek_api_key is None:
        pytest.skip(".env 未配置 DEEPSEEK_API_KEY")
    if (
        document_path.suffix.lower() == PDF_FILE_EXTENSION
        and settings.mineru_api_token is None
    ):
        pytest.skip("PDF 测试需要在 .env 配置 MINERU_API_TOKEN")


def _pipeline_timeout_seconds() -> float:
    raw_timeout = os.getenv(
        TIMEOUT_ENVIRONMENT_VARIABLE,
        str(DEFAULT_PIPELINE_TIMEOUT_SECONDS),
    )
    try:
        timeout_seconds = float(raw_timeout)
    except ValueError:
        pytest.fail(f"{TIMEOUT_ENVIRONMENT_VARIABLE} 必须是正数")
    if timeout_seconds <= 0:
        pytest.fail(f"{TIMEOUT_ENVIRONMENT_VARIABLE} 必须是正数")
    return timeout_seconds


def _test_file_name(document_path: Path, run_id: str) -> str:
    prefix = f"{TEST_FILE_PREFIX}-{run_id}-"
    suffix = document_path.suffix.lower()
    available_stem_length = MAX_FILE_NAME_LENGTH - len(prefix) - len(suffix)
    stem = document_path.stem[:available_stem_length]
    if not stem:
        stem = "tender"
    return f"{prefix}{stem}{suffix}"


def _print_header(
    document_path: Path,
    test_file_name: str,
    bucket_name: str,
    run_id: str,
) -> None:
    _print_separator()
    _print("招标文件解析 → LLM → 设备事实入库 · 端到端测试")
    _print(f"  源文件: {document_path}")
    _print(f"  测试文件名: {test_file_name}")
    _print(f"  run_id: {run_id}")
    _print(f"  唯一 MinIO 桶: {bucket_name}")
    _print(
        "  完整 LLM 输入输出: "
        + (
            "已启用"
            if _should_print_llm_input()
            else f"未启用（设置 {PRINT_LLM_INPUT_ENVIRONMENT_VARIABLE}=1 可开启）"
        )
    )
    _print("  提醒: 运行期间必须停止两个招标 Worker")


def _print_upload_result(
    result: UploadBidDocumentResult,
    bucket_name: str,
) -> None:
    section = result.section_analysis
    extraction = result.device_library_analysis
    _print_separator()
    _print("上传与任务入库")
    _print(f"  created: {result.created}")
    _print(f"  document_id: {result.document.id}")
    _print(f"  file_name: {result.document.file_name}")
    _print(f"  file_format: {result.document.file_format.value}")
    _print(f"  document_type: {result.document.document_type.value}")
    _print(f"  object_bucket: {bucket_name}")
    _print(f"  object_key: {result.document.object_key}")
    _print(f"  section_analysis_id: {section.id if section else '-'}")
    _print(f"  section_status: {section.status.value if section else '-'}")
    _print(f"  device_library_id: {extraction.id if extraction else '-'}")
    _print(f"  device_library_status: {extraction.status.value if extraction else '-'}")


def _print_json(output: BaseModel) -> None:
    _print(json.dumps(output.model_dump(mode="json"), ensure_ascii=False, indent=2))


def _should_print_llm_input() -> bool:
    """完整正文只允许由本地 E2E 运行者显式开启，避免默认控制台泄露。"""
    return (
        os.getenv(PRINT_LLM_INPUT_ENVIRONMENT_VARIABLE)
        == ENABLED_ENVIRONMENT_VALUE
    )


def _print_llm_input_messages(
    *,
    output_schema: type[BaseModel],
    system_prompt: str,
    user_prompt: str,
) -> None:
    """原样输出实际发送的两个 message content，不输出传输鉴权信息。"""
    if not _should_print_llm_input():
        return
    _print("  发送给 LLM 的完整 message content:")
    _print(f"    output_schema: {output_schema.__name__}")
    _print("    system message:")
    _print(system_prompt)
    _print("    user message:")
    _print(user_prompt)


def _json_text(value: object) -> str:
    if isinstance(value, tuple):
        value = [
            item.model_dump(mode="json") if isinstance(item, BaseModel) else item
            for item in value
        ]
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _message_content(response: httpx.Response) -> str:
    """从已经通过生产结构校验的响应中再次读取原始模型文本。"""
    try:
        body = response.json()
        content = body["choices"][0]["message"]["content"]
    except (
        IndexError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ) as error:
        raise RuntimeError(
            "structurally valid LLM response content could not be reread"
        ) from error
    if not isinstance(content, str):
        raise RuntimeError("structurally valid LLM message content is not text")
    return content


def _immediate_cause_summary(error: BaseException) -> str:
    """只展示生产包装异常的直接原因，避免展开可能含原文的深层异常输入。"""
    cause = error.__cause__
    if cause is None:
        return "无直接异常原因"
    normalized_message = " ".join(str(cause).split())
    if len(normalized_message) > MAX_DIAGNOSTIC_EXCEPTION_MESSAGE_CHARACTERS:
        normalized_message = (
            normalized_message[:MAX_DIAGNOSTIC_EXCEPTION_MESSAGE_CHARACTERS]
            + "…"
        )
    return f"{type(cause).__name__}: {normalized_message or '无错误信息'}"


def _print_invalid_llm_contract(
    response: httpx.Response,
    output_type: type[BaseModel],
) -> None:
    """区分响应信封、JSON 语法和 Pydantic 字段错误，并输出受限模型内容。"""
    _print_separator()
    _print("未通过契约校验的 LLM 输出")
    try:
        body = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        _print(f"  响应信封不是 JSON: {type(error).__name__}")
        return
    if not isinstance(body, dict):
        _print(f"  响应信封根类型错误: {type(body).__name__}")
        return
    try:
        choice = body["choices"][0]
        content = choice["message"]["content"]
    except (IndexError, KeyError, TypeError) as error:
        _print(f"  响应信封字段错误: {type(error).__name__}: {error}")
        _print(f"  响应信封顶层字段: {sorted(body)}")
        return
    if not isinstance(content, str):
        _print(f"  message.content 类型错误: {type(content).__name__}")
        return

    _print("  原始 message.content:")
    _print(_limited_invalid_llm_output(content))
    try:
        payload = json.loads(content)
    except json.JSONDecodeError as error:
        _print(
            "  JSON 语法错误: "
            f"line={error.lineno}, column={error.colno}, message={error.msg}"
        )
        return
    try:
        output_type.model_validate(payload)
    except ValidationError as error:
        validation_errors = error.errors(
            include_url=False,
            include_context=True,
            include_input=False,
        )
        _print("  Pydantic 校验错误（已排除输入值）:")
        _print(
            json.dumps(
                validation_errors,
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
        return
    _print("  Pydantic 结构有效；失败位于响应信封的其他生产校验。")


def _limited_invalid_llm_output(content: str) -> str:
    if len(content) <= MAX_INVALID_LLM_OUTPUT_CHARACTERS:
        return content
    return content[:MAX_INVALID_LLM_OUTPUT_CHARACTERS] + "\n…（输出已截断）"


def _print_separator() -> None:
    _print(OUTPUT_SEPARATOR_CHARACTER * OUTPUT_SEPARATOR_WIDTH)


def _print(text: str) -> None:
    # Windows 非 UTF-8 控制台可能无法编码 PDF 原文里的上标、单位或生僻符号。
    # 控制台只承担诊断展示，先对“不受当前终端支持”的字符做可逆转义，避免输出副作用
    # 中断已经通过生产契约校验的解析与数据库写入；内存中的事实原文不会被改写。
    console_encoding = sys.stdout.encoding or "utf-8"
    print(_console_safe_text(text, console_encoding), flush=True)


def _console_safe_text(text: str, encoding: str) -> str:
    """按指定控制台编码保留可显示字符，并转义其余字符。"""
    return text.encode(encoding, errors="backslashreplace").decode(encoding)
