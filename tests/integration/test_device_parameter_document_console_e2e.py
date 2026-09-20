r"""指定本地设备参数文档，输出生产提取流程以及真实 LLM 输入和输出。

本测试不访问 PostgreSQL 或 MinIO，但完整复用设备参数文档的生产链路：

- PDF 使用 ``MinerUApiClient + MinerUDocumentParser``；
- DOCX 使用 ``DocxDocumentParser``；
- 设备标题、正文事实和表格事实均由
  ``RunDeviceParameterLibraryExtractionHandler`` 编排；
- LLM 使用 ``DeepSeekBidDeviceLibraryLLM`` 的正式 Prompt、请求配置和响应契约。

PowerShell 用法::

    $env:RUN_INTEGRATION_TESTS="1"
    $env:DEVICE_PARAMETER_E2E_TEST_DOCUMENT="D:\\docs\\设备参数.pdf"
    $env:DEVICE_PARAMETER_E2E_PRINT_LLM_INPUT="1"
    .\\.venv\\Scripts\\python.exe -m pytest `
        tests/integration/test_device_parameter_document_console_e2e.py `
        -s -v --no-cov

路径也可以指向 DOCX。PDF 需要 ``MINERU_API_TOKEN``，两种格式都需要
``DEEPSEEK_API_KEY``。完整 LLM 输入包含设备参数原文，只有显式设置
``DEVICE_PARAMETER_E2E_PRINT_LLM_INPUT=1`` 才会打印；结构化输出和流程摘要
始终打印。测试只读取源文件，解析派生产物保留在内存中，不会写入数据库、
MinIO 或本地 JSON 文件。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO, TypeVar
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest
from pydantic import BaseModel
from starlette.datastructures import UploadFile

from app.agents.bid_device_library_output_schemas import (
    DeviceLineIdentificationOutput,
    SegmentFactExtractionOutput,
)
from app.application.extract_device_parameter_library import (
    RunDeviceParameterLibraryExtractionHandler,
)
from app.application.ports.bid_device_library_llm import (
    BidDeviceLibraryLLM,
    BidDevicePromptSource,
)
from app.application.ports.bid_device_library_repository import TenderDeviceBundle
from app.application.ports.document_parser import (
    DocumentParser,
    ParsedDocumentArtifacts,
)
from app.business.bid_parsing.tender_device_library import (
    TenderCandidateLine,
    TenderTableGrid,
)
from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceLibraryExtraction,
    BidDeviceLibraryStatus,
)
from app.domain.document_ir import DocumentBlockType
from app.domain.ori_document import DocumentFormat
from app.infrastructure.llm.deepseek_bid_device_library import (
    DeepSeekBidDeviceLibraryLLM,
)
from app.infrastructure.parsing.docx_document_parser import DocxDocumentParser
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_parser import MinerUDocumentParser
from app.shared.config import Settings, get_settings
from app.shared.constants import OBJECT_KEY_PREFIX


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
DOCUMENT_PATH_ENVIRONMENT_VARIABLE = "DEVICE_PARAMETER_E2E_TEST_DOCUMENT"
PRINT_LLM_INPUT_ENVIRONMENT_VARIABLE = "DEVICE_PARAMETER_E2E_PRINT_LLM_INPUT"
TIMEOUT_ENVIRONMENT_VARIABLE = "DEVICE_PARAMETER_E2E_TIMEOUT_SECONDS"
ENABLED_ENVIRONMENT_VALUE = "1"
DEFAULT_PIPELINE_TIMEOUT_SECONDS = 30 * 60
LOCAL_FILE_COPY_CHUNK_BYTES = 1024 * 1024
INITIAL_DOCUMENT_VERSION = 1
INITIAL_EXTRACTION_VERSION = 1
INITIAL_GENERATION = 1
INITIAL_ATTEMPT_COUNT = 1
TEST_WORKER_ID = "device-parameter-console-e2e"
TEST_ARTIFACT_PREFIX = "device-parameter-console-e2e"
EXTRACTION_UUID_NAME = "device-parameter-console-extraction"
SUPPORTED_FILE_FORMATS = {
    ".pdf": DocumentFormat.PDF,
    ".docx": DocumentFormat.DOCX,
}
OUTPUT_SEPARATOR_CHARACTER = "="
OUTPUT_SEPARATOR_WIDTH = 72
DISPLAY_INDEX_START = 1
EXPECTED_FINAL_STATUSES = {
    BidDeviceLibraryStatus.COMPLETED,
    BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
}


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE)
        != ENABLED_ENVIRONMENT_VALUE,
        reason="Set RUN_INTEGRATION_TESTS=1 to run the real parser and LLM test.",
    ),
]


OutputModel = TypeVar("OutputModel", bound=BaseModel)


class _LlmOperation(StrEnum):
    """设备参数路径实际允许触发的三类 LLM 操作。"""

    TITLE_IDENTIFICATION = "设备标题识别"
    TEXT_FACT_EXTRACTION = "正文事实提取"
    TABLE_FACT_EXTRACTION = "表格事实提取"


class _LocalReadOnlyStorage:
    """向生产解析器提供本地文件，并丢弃派生 JSON 的持久化写入。"""

    def __init__(self, source_path: Path) -> None:
        self._source_path = source_path
        self._object_key = str(source_path)

    async def put_document(
        self,
        stream: UploadFile,
        content_length: int,
        file_hash: str,
        file_format: DocumentFormat,
        object_key_prefix: str = OBJECT_KEY_PREFIX,
    ) -> str:
        """源文件由用户指定，禁止测试意外执行上传或覆盖。"""
        del stream, content_length, file_hash, file_format, object_key_prefix
        raise AssertionError("console test storage must not upload source documents")

    async def download_to(self, object_key: str, destination: BinaryIO) -> None:
        """使用固定缓冲区流式提供文件，避免一次性读取大型文档。"""
        if object_key != self._object_key:
            raise ValueError("parser requested an unexpected local object key")
        with self._source_path.open("rb") as source:
            shutil.copyfileobj(
                source,
                destination,
                length=LOCAL_FILE_COPY_CHUNK_BYTES,
            )

    async def put_json(self, object_key: str, payload: object) -> str:
        """解析结果已由返回值持有，不重复保存可能很大的 JSON。"""
        del payload
        return object_key


class _ConsoleDocumentParser:
    """委托生产解析器，并输出解析阶段的外部可观察摘要。"""

    def __init__(self, delegate: DocumentParser) -> None:
        self._delegate = delegate

    async def parse(self, document: BidDocument) -> ParsedDocumentArtifacts:
        _print_process("开始解析文档", f"格式={document.file_format.value}")
        artifacts = await self._delegate.parse(document)
        document_ir = artifacts.document_ir
        blocks = tuple(
            block for page in document_ir.pages for block in page.blocks
        )
        title_count = sum(
            block.type is DocumentBlockType.TITLE for block in blocks
        )
        _print_process(
            "解析完成",
            (
                f"物理页={document_ir.page_count}；结构块={len(blocks)}；"
                f"TITLE={title_count}"
            ),
        )
        return artifacts


class _ConsoleDeepSeekDeviceParameterLLM(DeepSeekBidDeviceLibraryLLM):
    """保持生产请求行为，并按显式开关打印即将发送的实际消息。"""

    async def _request(
        self,
        system_prompt: str,
        user_prompt: str,
        output_type: type[OutputModel],
    ) -> OutputModel:
        # 这里接收父类即将序列化的最终字符串，避免测试重新构造 Prompt 后与
        # 真实请求发生漂移。鉴权头、API Key 和 HTTP 响应信封均不会打印。
        if _should_print_llm_input():
            _print("  发送给 LLM 的完整输入：")
            _print(f"    output_schema: {output_type.__name__}")
            _print("    system message:")
            _print(system_prompt)
            _print("    user message:")
            _print(user_prompt)
        return await super()._request(system_prompt, user_prompt, output_type)


class _ConsoleTracingDeviceParameterLLM:
    """委托真实 LLM，并打印每次已经通过生产契约校验的结构化输出。"""

    def __init__(self, delegate: BidDeviceLibraryLLM) -> None:
        self._delegate = delegate
        self._call_counts = {operation: 0 for operation in _LlmOperation}

    @property
    def model_name(self) -> str:
        return self._delegate.model_name

    @property
    def total_call_count(self) -> int:
        return sum(self._call_counts.values())

    async def identify_device_parameter_titles(
        self,
        titles: tuple[TenderCandidateLine, ...],
    ) -> DeviceLineIdentificationOutput:
        return await self._trace(
            operation=_LlmOperation.TITLE_IDENTIFICATION,
            input_summary=f"TITLE 候选={len(titles)}",
            request=self._delegate.identify_device_parameter_titles(titles),
        )

    async def extract_segment_facts(
        self,
        device_name: str,
        items: tuple[BidDevicePromptSource, ...],
    ) -> SegmentFactExtractionOutput:
        return await self._trace(
            operation=_LlmOperation.TEXT_FACT_EXTRACTION,
            input_summary=f"设备={device_name}；来源行={len(items)}",
            request=self._delegate.extract_segment_facts(device_name, items),
        )

    async def extract_table_facts(
        self,
        device_name: str,
        grid: TenderTableGrid,
    ) -> SegmentFactExtractionOutput:
        cell_count = sum(len(row) for row in grid.rows)
        return await self._trace(
            operation=_LlmOperation.TABLE_FACT_EXTRACTION,
            input_summary=(
                f"设备={device_name}；逻辑行={len(grid.rows)}；"
                f"单元格={cell_count}"
            ),
            request=self._delegate.extract_table_facts(device_name, grid),
        )

    async def _trace(
        self,
        *,
        operation: _LlmOperation,
        input_summary: str,
        request: Awaitable[OutputModel],
    ) -> OutputModel:
        self._call_counts[operation] += 1
        call_number = self._call_counts[operation]
        _print_separator()
        _print(f"LLM 调用：{operation.value} #{call_number}")
        _print(f"  输入摘要：{input_summary}")
        try:
            output = await request
        except Exception as error:
            # 不输出请求头、密钥或可能携带远程响应正文的异常字符串。
            _print(f"  调用失败：{type(error).__name__}")
            raise
        _print("  已通过生产结构与原文来源契约校验的 LLM 输出：")
        _print_json(output)
        return output


class _InMemoryDocumentRepository:
    """仅满足应用用例读取文档和记录页数的最小仓储。"""

    def __init__(self, document: BidDocument) -> None:
        self.document = document

    async def get_by_id(self, document_id: UUID) -> BidDocument | None:
        return self.document if document_id == self.document.id else None

    async def update_page_count(
        self,
        document_id: UUID,
        page_count: int | None,
    ) -> BidDocument:
        if document_id != self.document.id:
            raise ValueError("page count update targeted an unexpected document")
        self.document = BidDocument(
            id=self.document.id,
            file_name=self.document.file_name,
            file_format=self.document.file_format,
            file_hash=self.document.file_hash,
            version=self.document.version,
            upload_date=self.document.upload_date,
            page_count=page_count,
            object_key=self.document.object_key,
            document_type=self.document.document_type,
        )
        _print_process("保存解析页数", f"page_count={page_count}")
        return self.document


class _InMemoryLibraryRepository:
    """接住生产应用用例的终态，避免控制台测试修改真实数据库。"""

    def __init__(self, extraction: BidDeviceLibraryExtraction) -> None:
        self.extraction = extraction
        self.artifacts: ParsedDocumentArtifacts | None = None
        self.devices: tuple[TenderDeviceBundle, ...] = ()
        self.finalized = False

    async def get_by_id(
        self,
        extraction_id: UUID,
    ) -> BidDeviceLibraryExtraction | None:
        return self.extraction if extraction_id == self.extraction.id else None

    async def save_parse_artifacts(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        artifacts: ParsedDocumentArtifacts,
    ) -> BidDeviceLibraryExtraction:
        self._validate_fence(extraction_id, worker_id, generation)
        self.artifacts = artifacts
        self.extraction = self.extraction.model_copy(
            update={
                "middle_json_object_key": artifacts.middle_json_object_key,
                "content_list_object_key": artifacts.content_list_object_key,
                "document_ir_object_key": artifacts.document_ir_object_key,
                "version": self.extraction.version + INITIAL_EXTRACTION_VERSION,
                "updated_at": datetime.now(UTC),
            }
        )
        _print_process(
            "保存解析产物",
            f"document_ir_object_key={artifacts.document_ir_object_key}",
        )
        return self.extraction

    async def finalize(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        *,
        status: BidDeviceLibraryStatus,
        extraction_path: BidDeviceExtractionPath,
        model_name: str,
        vision_model_name: str | None,
        prompt_versions: dict[str, str],
        review_issues: tuple[str, ...],
        devices: tuple[TenderDeviceBundle, ...],
    ) -> BidDeviceLibraryExtraction:
        self._validate_fence(extraction_id, worker_id, generation)
        self.devices = devices
        self.finalized = True
        self.extraction = self.extraction.model_copy(
            update={
                "status": status,
                "extraction_path": extraction_path,
                "llm_model_name": model_name,
                "vision_model_name": vision_model_name,
                "prompt_versions": prompt_versions,
                "review_issues": review_issues,
                "lease_owner": None,
                "lease_until": None,
                "version": self.extraction.version + INITIAL_EXTRACTION_VERSION,
                "updated_at": datetime.now(UTC),
            }
        )
        _print_process(
            "生成提取终态",
            (
                f"status={status.value}；设备={len(devices)}；"
                f"复核项={len(review_issues)}"
            ),
        )
        return self.extraction

    async def require_human_review(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        *,
        extraction_path: BidDeviceExtractionPath,
        model_name: str,
        vision_model_name: str | None,
        prompt_versions: dict[str, str],
        review_issues: tuple[str, ...],
        devices: tuple[TenderDeviceBundle, ...],
    ) -> BidDeviceLibraryExtraction:
        return await self.finalize(
            extraction_id,
            worker_id,
            generation,
            status=BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
            extraction_path=extraction_path,
            model_name=model_name,
            vision_model_name=vision_model_name,
            prompt_versions=prompt_versions,
            review_issues=review_issues,
            devices=devices,
        )

    def _validate_fence(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
    ) -> None:
        if extraction_id != self.extraction.id:
            raise ValueError("repository received an unexpected extraction id")
        if worker_id != TEST_WORKER_ID:
            raise ValueError("repository received an unexpected worker id")
        if generation != self.extraction.generation:
            raise ValueError("repository received an unexpected generation")


class _UnexpectedArtifactReader:
    """新建测试任务必须走解析器，任何旧产物读取都说明流程发生漂移。"""

    async def load_document_ir(self, object_key: str):
        del object_key
        raise AssertionError("new console extraction must not reuse DocumentIR")

    async def open_source(self, object_key: str) -> BinaryIO:
        del object_key
        raise AssertionError("device parameter path must not reopen source artifacts")


class TestDeviceParameterDocumentConsoleE2E:
    """真实解析指定设备参数文件，并打印流程、LLM 输入及输出。"""

    @pytest.mark.asyncio
    async def test_parse_document_and_print_pipeline_llm_io(self) -> None:
        document_path = _required_document_path()
        settings = get_settings()
        if settings.deepseek_api_key is None:
            pytest.fail(".env 未配置 DEEPSEEK_API_KEY，无法调用真实 LLM")

        file_format = SUPPORTED_FILE_FORMATS[document_path.suffix.lower()]
        storage = _LocalReadOnlyStorage(document_path)
        document = _build_document(document_path, file_format)
        extraction = _build_extraction(document)
        document_repository = _InMemoryDocumentRepository(document)
        library_repository = _InMemoryLibraryRepository(extraction)
        llm = _build_llm(settings)
        handler = RunDeviceParameterLibraryExtractionHandler(
            document_repository=document_repository,
            library_repository=library_repository,
            parser=_ConsoleDocumentParser(
                _build_document_parser(settings, storage, file_format)
            ),
            artifact_reader=_UnexpectedArtifactReader(),
            llm=llm,
            prompt_batch_characters=settings.bid_device_prompt_batch_characters,
            fact_batch_max_fields=settings.bid_device_fact_batch_max_fields,
        )

        _print_header(document_path, file_format, llm.model_name)
        async with asyncio.timeout(_pipeline_timeout_seconds()):
            result = await handler.execute(
                extraction.id,
                worker_id=TEST_WORKER_ID,
                generation=extraction.generation,
            )
        _print_result(result, library_repository.devices, llm.total_call_count)

        assert library_repository.artifacts is not None
        assert library_repository.finalized
        assert result.status in EXPECTED_FINAL_STATUSES
        assert result.document_ir_object_key is not None
        assert all(
            bundle.device.fact_count == len(bundle.facts)
            for bundle in library_repository.devices
        )


def _required_document_path() -> Path:
    """读取用户指定路径，并在任何远程调用前完成文件边界校验。"""
    raw_path = os.getenv(DOCUMENT_PATH_ENVIRONMENT_VARIABLE)
    if not raw_path:
        pytest.skip(f"未设置 {DOCUMENT_PATH_ENVIRONMENT_VARIABLE}")
    document_path = Path(raw_path).expanduser().resolve()
    if not document_path.is_file():
        pytest.fail(f"设备参数文档不存在: {document_path}")
    if document_path.suffix.lower() not in SUPPORTED_FILE_FORMATS:
        pytest.fail(f"设备参数文档只支持 PDF 或 DOCX: {document_path}")
    return document_path


def _build_document(
    document_path: Path,
    file_format: DocumentFormat,
) -> BidDocument:
    """使用真实文件元数据构造生产解析端口所需的文档快照。"""
    return BidDocument(
        id=uuid5(NAMESPACE_URL, document_path.as_uri()),
        file_name=document_path.name,
        file_format=file_format,
        file_hash=_sha256(document_path),
        version=INITIAL_DOCUMENT_VERSION,
        upload_date=datetime.now(UTC),
        page_count=None,
        object_key=str(document_path),
        document_type=BidDocumentType.DEVICE_PARAMETER_DOCUMENT,
    )


def _build_extraction(document: BidDocument) -> BidDeviceLibraryExtraction:
    """构造带有效租约的内存提取任务，模拟 Worker 已完成领取。"""
    now = datetime.now(UTC)
    return BidDeviceLibraryExtraction(
        id=uuid5(document.id, EXTRACTION_UUID_NAME),
        document_id=document.id,
        status=BidDeviceLibraryStatus.EXTRACTING,
        version=INITIAL_EXTRACTION_VERSION,
        generation=INITIAL_GENERATION,
        attempt_count=INITIAL_ATTEMPT_COUNT,
        lease_owner=TEST_WORKER_ID,
        lease_until=now + timedelta(seconds=_pipeline_timeout_seconds()),
        created_at=now,
        updated_at=now,
    )


def _build_document_parser(
    settings: Settings,
    storage: _LocalReadOnlyStorage,
    file_format: DocumentFormat,
) -> DocumentParser:
    """按正式 Worker 的格式路由参数组装对应生产解析器。"""
    if file_format is DocumentFormat.DOCX:
        return DocxDocumentParser(
            storage=storage,
            artifact_prefix=TEST_ARTIFACT_PREFIX,
        )
    if file_format is not DocumentFormat.PDF:
        raise ValueError(f"不支持的设备参数文档格式: {file_format}")
    if settings.mineru_api_token is None:
        pytest.fail(".env 未配置 MINERU_API_TOKEN，无法解析真实 PDF")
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
        artifact_prefix=TEST_ARTIFACT_PREFIX,
    )


def _build_llm(settings: Settings) -> _ConsoleTracingDeviceParameterLLM:
    """按正式设备参数 Worker 配置组装真实 DeepSeek 适配器。"""
    if settings.deepseek_api_key is None:
        raise ValueError("DEEPSEEK_API_KEY must be configured")
    delegate = _ConsoleDeepSeekDeviceParameterLLM(
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.bid_device_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )
    return _ConsoleTracingDeviceParameterLLM(delegate)


def _pipeline_timeout_seconds() -> float:
    """解析全流程超时并拒绝非法值，防止外部服务永久阻塞。"""
    raw_timeout = os.getenv(TIMEOUT_ENVIRONMENT_VARIABLE)
    if raw_timeout is None:
        return float(DEFAULT_PIPELINE_TIMEOUT_SECONDS)
    try:
        timeout_seconds = float(raw_timeout)
    except ValueError:
        pytest.fail(f"{TIMEOUT_ENVIRONMENT_VARIABLE} 必须是正数")
    if timeout_seconds <= 0:
        pytest.fail(f"{TIMEOUT_ENVIRONMENT_VARIABLE} 必须是正数")
    return timeout_seconds


def _sha256(document_path: Path) -> str:
    """流式计算文件哈希，确保测试元数据与指定文件内容一致。"""
    digest = hashlib.sha256()
    with document_path.open("rb") as source:
        while chunk := source.read(LOCAL_FILE_COPY_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _should_print_llm_input() -> bool:
    """只有本地运行者显式确认后才把完整设备正文输出到控制台。"""
    return (
        os.getenv(PRINT_LLM_INPUT_ENVIRONMENT_VARIABLE)
        == ENABLED_ENVIRONMENT_VALUE
    )


def _print_header(
    document_path: Path,
    file_format: DocumentFormat,
    model_name: str,
) -> None:
    _print_separator()
    _print("设备参数文档解析 → LLM → 设备事实 · 控制台端到端测试")
    _print(f"  文档路径：{document_path}")
    _print(f"  文件格式：{file_format.value}")
    _print(f"  LLM 模型：{model_name}")
    _print(
        "  完整 LLM 输入："
        + (
            "已启用"
            if _should_print_llm_input()
            else f"未启用（设置 {PRINT_LLM_INPUT_ENVIRONMENT_VARIABLE}=1）"
        )
    )


def _print_result(
    result: BidDeviceLibraryExtraction,
    bundles: tuple[TenderDeviceBundle, ...],
    llm_call_count: int,
) -> None:
    _print_separator()
    _print("最终提取结果")
    _print(f"  status：{result.status.value}")
    _print(f"  LLM 调用总数：{llm_call_count}")
    _print(f"  review_issues：{list(result.review_issues)}")
    _print(f"  设备总数：{len(bundles)}")
    for device_index, bundle in enumerate(
        bundles,
        start=DISPLAY_INDEX_START,
    ):
        _print(f"  {device_index}. 设备：{bundle.device.name}")
        for fact in bundle.facts:
            _print(
                f"     - [{fact.fact_status.value}] {fact.fact_text} "
                f"(来源数={len(fact.source_refs)})"
            )


def _print_process(stage: str, detail: str) -> None:
    _print_separator()
    _print(f"流程：{stage}")
    _print(f"  {detail}")


def _print_json(output: BaseModel) -> None:
    _print(json.dumps(output.model_dump(mode="json"), ensure_ascii=False, indent=2))


def _print_separator() -> None:
    _print(OUTPUT_SEPARATOR_CHARACTER * OUTPUT_SEPARATOR_WIDTH)


def _print(text: str) -> None:
    print(text, flush=True)
