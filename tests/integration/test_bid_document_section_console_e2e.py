"""指定本地招标文件，打印真实解析后的目录候选和真实 LLM 输出。

本测试不经过数据库和 MinIO，但解析、目录抽取和 LLM 选择全部复用生产代码：

- PDF：``MinerUApiClient + MinerUDocumentParser``；
- DOCX：``DocxDocumentParser``，其内部使用 ``python-docx + lxml``；
- 目录：``TenderSectionCatalogExtractor``；
- LLM：``DeepSeekBidDocumentSectionSelector``。

用法::

    $env:RUN_INTEGRATION_TESTS="1"
    $env:TENDER_SECTION_TEST_DOCUMENT="D:\\docs\\招标文件.pdf"
    .\\.venv\\Scripts\\python.exe -m pytest `
        tests/integration/test_bid_document_section_console_e2e.py -s -v

DOCX 使用相同命令，只需把路径改为 ``.docx``。未设置文档路径时自动跳过。
PDF 要求官方 MinerU API 可访问且配置 ``MINERU_API_TOKEN``；两种格式都要求
``.env`` 已配置 ``DEEPSEEK_API_KEY``。测试只把清洗后的目录候选发送给 LLM，
不发送正文。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO
from uuid import NAMESPACE_URL, uuid5

import pytest
from starlette.datastructures import UploadFile

from app.agents.bid_document_section_output_schemas import (
    UNKNOWN_SECTION_IDENTIFIER,
)
from app.application.ports.document_parser import DocumentParser
from app.business.bid_parsing.tender_section_catalog import (
    TenderSectionCatalogExtractor,
)
from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.ori_document import DocumentFormat
from app.infrastructure.llm.deepseek_bid_document_section_selector import (
    DeepSeekBidDocumentSectionSelector,
)
from app.infrastructure.parsing.docx_document_parser import DocxDocumentParser
from app.infrastructure.parsing.local_docx_tender_directory_fallback import (
    LocalDocxTenderDirectoryFallback,
)
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_parser import MinerUDocumentParser
from app.shared.config import Settings, get_settings
from app.shared.constants import OBJECT_KEY_PREFIX


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
DOCUMENT_PATH_ENVIRONMENT_VARIABLE = "TENDER_SECTION_TEST_DOCUMENT"
TIMEOUT_ENVIRONMENT_VARIABLE = "TENDER_SECTION_TEST_TIMEOUT_SECONDS"
DEFAULT_PIPELINE_TIMEOUT_SECONDS = 30 * 60
LOCAL_FILE_COPY_CHUNK_BYTES = 1024 * 1024
TEST_ARTIFACT_PREFIX = "bid-section-console-test"
SUPPORTED_FILE_FORMATS = {
    ".pdf": DocumentFormat.PDF,
    ".docx": DocumentFormat.DOCX,
}
OUTPUT_SEPARATOR_CHARACTER = "="
OUTPUT_SEPARATOR_WIDTH = 60


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) != "1",
        reason="Set RUN_INTEGRATION_TESTS=1 to run the real parser and LLM test.",
    ),
]


class _LocalDocumentStorage:
    """把指定本地文件提供给生产解析器，并丢弃测试派生 JSON。

    生产解析器只依赖 ``ObjectStorage`` 端口。该适配器仅替换文件传输位置，
    不替换任何解析行为；PDF 仍发送给真实 MinerU，DOCX 仍进入真实 OOXML
    提取器。派生 JSON 已存在于返回的 ``ParsedDocumentArtifacts`` 中，本诊断
    测试无需再把同一内容写入 MinIO。
    """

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
        """禁止测试流程意外写入源文档；本方法不应被解析器调用。"""
        del stream, content_length, file_hash, file_format, object_key_prefix
        raise AssertionError("console test storage does not upload source documents")

    async def download_to(self, object_key: str, destination: BinaryIO) -> None:
        """以固定大小缓冲区把用户指定文件流式交给生产解析器。"""
        if object_key != self._object_key:
            raise ValueError("parser requested an unexpected local object key")
        with self._source_path.open("rb") as source:
            shutil.copyfileobj(
                source,
                destination,
                length=LOCAL_FILE_COPY_CHUNK_BYTES,
            )

    async def put_json(self, object_key: str, payload: object) -> str:
        """返回稳定测试对象键，不在磁盘重复保存可能很大的解析产物。"""
        del payload
        return object_key


class TestBidDocumentSectionConsoleE2E:
    """真实解析一个本地招标文件，并把 LLM 输入和输出打印到控制台。"""

    @pytest.mark.asyncio
    async def test_parse_local_tender_and_print_llm_result(self) -> None:
        document_path = _required_document_path()
        settings = get_settings()
        if settings.deepseek_api_key is None:
            pytest.fail(".env 未配置 DEEPSEEK_API_KEY，无法调用真实 LLM")

        file_format = SUPPORTED_FILE_FORMATS[document_path.suffix.lower()]
        storage = _LocalDocumentStorage(document_path)
        document = _build_bid_document(document_path, file_format)
        parser = _build_document_parser(settings, storage, file_format)
        selector = _build_section_selector(settings)
        pipeline_timeout_seconds = _pipeline_timeout_seconds()

        async with asyncio.timeout(pipeline_timeout_seconds):
            # 此处直接调用生产解析器。测试不会构造或注入 DocumentIR 假数据。
            artifacts = await parser.parse(document)
            sections = TenderSectionCatalogExtractor().extract(artifacts.document_ir)
            if not sections and file_format is DocumentFormat.DOCX:
                # 与后台任务一致：只有现有 DOCX 目录规则返回空时，才重新
                # 读取本地文件执行 OOXML 分页行兜底，不上传 MinerU。
                sections = await LocalDocxTenderDirectoryFallback(
                    storage=storage
                ).extract(document)
            if not sections:
                raise AssertionError(
                    "真实解析已完成，但没有提取到可发送给 LLM 的目录候选"
                )

            _print_separator()
            _print("传给 LLM 的目录候选")
            _print_separator()
            for section in sections:
                _print(f"{section.identifier} {section.title}")

            # 生产选择器内部会用相同 sections 构造请求并执行白名单校验。
            output = await selector.select_section(sections)

            _print("")
            _print_separator()
            _print("LLM 输出")
            _print_separator()
            _print(output.model_dump_json())

        allowed_identifiers = {
            section.identifier for section in sections
        } | {UNKNOWN_SECTION_IDENTIFIER}
        assert output.section_identifier in allowed_identifiers


def _required_document_path() -> Path:
    """读取并严格校验用户指定的本地招标文件路径。"""
    raw_path = os.getenv(DOCUMENT_PATH_ENVIRONMENT_VARIABLE)
    if not raw_path:
        pytest.skip(f"未设置 {DOCUMENT_PATH_ENVIRONMENT_VARIABLE}")
    document_path = Path(raw_path).expanduser().resolve()
    if not document_path.is_file():
        pytest.fail(f"招标文件不存在: {document_path}")
    if document_path.suffix.lower() not in SUPPORTED_FILE_FORMATS:
        pytest.fail(f"招标文件只支持 PDF 或 DOCX: {document_path}")
    return document_path


def _build_bid_document(
    document_path: Path,
    file_format: DocumentFormat,
) -> BidDocument:
    """为生产解析器构造只包含真实本地文件信息的招标文档快照。"""
    return BidDocument(
        id=uuid5(NAMESPACE_URL, document_path.as_uri()),
        file_name=document_path.name,
        file_format=file_format,
        file_hash=_sha256(document_path),
        version=1,
        upload_date=datetime.now(UTC),
        page_count=None,
        object_key=str(document_path),
        document_type=BidDocumentType.TENDER_DOCUMENT,
    )


def _build_document_parser(
    settings: Settings,
    storage: _LocalDocumentStorage,
    file_format: DocumentFormat,
) -> DocumentParser:
    """按文件格式直接组装对应的生产解析器，避免测试替代解析行为。"""
    if file_format is DocumentFormat.DOCX:
        # DOCX 始终走项目现有本地 python-docx + lxml 解析链路，不应要求
        # 与该格式无关的 MinerU Token，也不应把 DOCX 解析器伪装成 PDF 分支。
        return DocxDocumentParser(
            storage=storage,
            artifact_prefix=TEST_ARTIFACT_PREFIX,
        )

    if file_format is not DocumentFormat.PDF:
        raise ValueError(f"不支持的招标文件格式: {file_format}")
    if settings.mineru_api_token is None:
        raise RuntimeError("MINERU_API_TOKEN is required for the PDF parser")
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


def _build_section_selector(settings: Settings) -> DeepSeekBidDocumentSectionSelector:
    """按正式 Worker 的 DeepSeek 参数组装真实章节选择器。"""
    if settings.deepseek_api_key is None:
        raise ValueError("DEEPSEEK_API_KEY must be configured")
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


def _pipeline_timeout_seconds() -> float:
    """解析显式的全流程超时，防止外部服务异常时测试永久挂起。"""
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
    """流式计算真实文件哈希，避免为大型招标文件一次性分配内存。"""
    digest = hashlib.sha256()
    with document_path.open("rb") as source:
        while chunk := source.read(LOCAL_FILE_COPY_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _print_separator() -> None:
    _print(OUTPUT_SEPARATOR_CHARACTER * OUTPUT_SEPARATOR_WIDTH)


def _print(text: str) -> None:
    print(text, flush=True)
