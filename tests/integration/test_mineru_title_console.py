r"""使用项目生产 MinerU 解析器输出指定 PDF 中识别到的全部标题。

本测试直接复用 ``MinerUDocumentParser``、``MinerUApiClient`` 和
``MinerUDocumentIRNormalizer``。本地只读存储适配器负责把指定 PDF 流式交给
生产解析器；解析派生 JSON 由测试进程持有，不写入 PostgreSQL、MinIO 或本地
文件，也不会调用 DeepSeek。

用法::

    $env:RUN_INTEGRATION_TESTS="1"
    $env:PYTHONIOENCODING="utf-8"
    .\.venv\Scripts\python.exe -m pytest `
        tests/integration/test_mineru_title_console.py -s -v --no-cov

未设置 ``MINERU_TITLE_TEST_PDF`` 时使用本次指定的默认测试文档；未显式启用
集成测试时自动跳过，避免日常测试意外上传文件并创建远程 MinerU 任务。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO
from uuid import NAMESPACE_URL, uuid5

import pytest
from starlette.datastructures import UploadFile

from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.document_ir import DocumentBlock, DocumentBlockType, DocumentPage
from app.domain.ori_document import DocumentFormat
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_parser import MinerUDocumentParser
from app.shared.config import Settings, get_settings
from app.shared.constants import OBJECT_KEY_PREFIX


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
DOCUMENT_PATH_ENVIRONMENT_VARIABLE = "MINERU_TITLE_TEST_PDF"
TIMEOUT_ENVIRONMENT_VARIABLE = "MINERU_TITLE_TEST_TIMEOUT_SECONDS"
DEFAULT_DOCUMENT_PATH = Path(
    r"D:\测试文档\包含招标器械的文档"
) / "2026年医疗设备采购项目（第一批医疗设备）招标文件（2026022702）.pdf"
DEFAULT_PIPELINE_TIMEOUT_SECONDS = 30 * 60
LOCAL_FILE_COPY_CHUNK_BYTES = 1024 * 1024
INITIAL_DOCUMENT_VERSION = 1
TEST_ARTIFACT_PREFIX = "mineru-title-console-test"
PDF_FILE_SUFFIX = ".pdf"
OUTPUT_SEPARATOR_CHARACTER = "="
OUTPUT_SEPARATOR_WIDTH = 60
FIRST_DISPLAY_INDEX = 1
UNKNOWN_LOCATION_LABEL = "未知"


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) != "1",
        reason="Set RUN_INTEGRATION_TESTS=1 to run the real MinerU test.",
    ),
]


@dataclass(frozen=True, slots=True)
class _LocatedTitle:
    """保存标题块及其所在物理页，供控制台按文档顺序完整输出。"""

    physical_page_number: int | None
    block: DocumentBlock


class _LocalReadOnlyStorage:
    """向生产解析器提供本地 PDF，并丢弃测试生成的派生 JSON。"""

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
        """禁止测试流程意外覆盖或上传本地源文件。"""
        del stream, content_length, file_hash, file_format, object_key_prefix
        raise AssertionError("MinerU title console storage must not upload documents")

    async def download_to(
        self,
        object_key: str,
        destination: BinaryIO,
    ) -> None:
        """按固定缓冲区流式读取源文件，避免大型 PDF 一次性载入内存。"""
        if object_key != self._object_key:
            raise ValueError("parser requested an unexpected local object key")
        with self._source_path.open("rb") as source:
            shutil.copyfileobj(
                source,
                destination,
                length=LOCAL_FILE_COPY_CHUNK_BYTES,
            )

    async def put_json(self, object_key: str, payload: object) -> str:
        """解析器返回值已包含 DocumentIR，测试不重复持久化大体积 JSON。"""
        del payload
        return object_key


class TestMinerUTitleConsole:
    """真实解析指定医疗设备招标 PDF，并输出全部 TITLE 结构块。"""

    @pytest.mark.asyncio
    async def test_parse_pdf_and_print_all_titles(self) -> None:
        """标题必须非空，并严格按照 DocumentIR 页序和块序完整输出。"""
        document_path = _required_pdf_path()
        settings = get_settings()
        if settings.mineru_api_token is None:
            pytest.skip(".env 未配置 MINERU_API_TOKEN，无法调用真实 MinerU")

        storage = _LocalReadOnlyStorage(document_path)
        document = _build_bid_document(document_path)
        parser = _build_mineru_parser(settings, storage)

        # 全流程外层超时用于约束上传、远程任务轮询和结果下载的总耗时；具体
        # HTTP 请求仍由生产客户端应用连接、读取、上传及有界重试配置。
        async with asyncio.timeout(_pipeline_timeout_seconds()):
            artifacts = await parser.parse(document)

        titles = _located_titles(artifacts.document_ir.pages)

        _print_separator()
        _print("MinerU 解析后的全部标题")
        _print_separator()
        _print(f"文档：{document_path.name}")
        _print(f"物理页数：{artifacts.document_ir.page_count}")
        _print(f"标题总数：{len(titles)}")
        _print("")
        for display_index, title in enumerate(titles, start=FIRST_DISPLAY_INDEX):
            page_label = _optional_number_label(title.physical_page_number)
            level_label = _optional_number_label(title.block.level)
            _print(
                f"{display_index}. [物理页：{page_label}] "
                f"[标题级别：{level_label}] {title.block.text}"
            )

        assert artifacts.document_ir.page_count is not None
        assert artifacts.document_ir.page_count > 0
        assert titles, "MinerU 解析成功，但项目未识别出任何 TITLE 标题块"
        assert all(title.block.text.strip() for title in titles)
        assert all(title.block.type is DocumentBlockType.TITLE for title in titles)


def _required_pdf_path() -> Path:
    """取得默认或环境变量指定的 PDF，并在远程调用前完成边界校验。"""
    raw_path = os.getenv(DOCUMENT_PATH_ENVIRONMENT_VARIABLE)
    document_path = Path(raw_path) if raw_path else DEFAULT_DOCUMENT_PATH
    resolved_path = document_path.expanduser().resolve()
    if not resolved_path.is_file():
        pytest.fail(f"测试 PDF 不存在: {resolved_path}")
    if resolved_path.suffix.casefold() != PDF_FILE_SUFFIX:
        pytest.fail(f"{DOCUMENT_PATH_ENVIRONMENT_VARIABLE} 必须指向 PDF 文件")
    return resolved_path


def _build_bid_document(document_path: Path) -> BidDocument:
    """用真实文件元数据构造满足生产解析端口的不可变招标文档快照。"""
    return BidDocument(
        id=uuid5(NAMESPACE_URL, document_path.as_uri()),
        file_name=document_path.name,
        file_format=DocumentFormat.PDF,
        file_hash=_sha256(document_path),
        version=INITIAL_DOCUMENT_VERSION,
        upload_date=datetime.now(UTC),
        page_count=None,
        object_key=str(document_path),
        document_type=BidDocumentType.TENDER_DOCUMENT,
    )


def _build_mineru_parser(
    settings: Settings,
    storage: _LocalReadOnlyStorage,
) -> MinerUDocumentParser:
    """完全使用项目配置组装招标 PDF 的生产 MinerU 解析链路。"""
    if settings.mineru_api_token is None:
        raise ValueError("MINERU_API_TOKEN must be configured")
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
    return MinerUDocumentParser(
        storage=storage,
        client=client,
        artifact_prefix=TEST_ARTIFACT_PREFIX,
    )


def _pipeline_timeout_seconds() -> float:
    """读取测试总超时并拒绝零、负数或非法格式，避免远程任务永久等待。"""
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
    """流式计算源 PDF 哈希，确保测试文档元数据与实际文件一致。"""
    digest = hashlib.sha256()
    with document_path.open("rb") as source:
        while chunk := source.read(LOCAL_FILE_COPY_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _located_titles(pages: tuple[DocumentPage, ...]) -> tuple[_LocatedTitle, ...]:
    """选择全部 TITLE 块，保留原始顺序、重复标题及物理页定位。"""
    return tuple(
        _LocatedTitle(
            physical_page_number=page.physical_page_number,
            block=block,
        )
        for page in pages
        for block in page.blocks
        if block.type is DocumentBlockType.TITLE
    )


def _optional_number_label(value: int | None) -> str:
    """把可空页码或标题级别转换为稳定、易读的控制台文本。"""
    return str(value) if value is not None else UNKNOWN_LOCATION_LABEL


def _print_separator() -> None:
    """输出固定宽度分隔线，便于从 pytest 日志定位标题列表。"""
    _print(OUTPUT_SEPARATOR_CHARACTER * OUTPUT_SEPARATOR_WIDTH)


def _print(text: str) -> None:
    """立即刷新控制台，避免远程解析结束后才显示诊断结果。"""
    print(text, flush=True)
