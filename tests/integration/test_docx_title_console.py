r"""使用项目现有 DOCX 解析链路，并把识别出的标题文本打印到控制台。

本测试直接复用生产代码中的 ``DocxDocumentParser`` 和
``DocxOOXMLExtractor``，但不访问 PostgreSQL、MinIO、MinerU 或 DeepSeek。
本地存储适配器仅把指定 DOCX 交给生产解析器，解析产生的 DocumentIR JSON
不会写入本地文件或对象存储。

用法::

    $env:RUN_INTEGRATION_TESTS="1"
    $env:PYTHONIOENCODING="utf-8"
    .\.venv\Scripts\python.exe -m pytest `
        tests/integration/test_docx_title_console.py -s -v --no-cov

未设置 ``DOCX_TITLE_TEST_DOCUMENT`` 时使用本次指定的默认测试文档；未显式
启用集成测试时自动跳过，避免日常测试依赖本机外部文件。
"""

from __future__ import annotations

import hashlib
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO
from uuid import NAMESPACE_URL, uuid5

import pytest

from app.domain.document_ir import DocumentBlock, DocumentBlockType, DocumentPage
from app.domain.ori_document import DocumentFormat, OriDocument
from app.infrastructure.parsing.docx_document_parser import DocxDocumentParser


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
DOCUMENT_PATH_ENVIRONMENT_VARIABLE = "DOCX_TITLE_TEST_DOCUMENT"
DEFAULT_DOCUMENT_PATH = Path(
    r"D:\测试文档\包含招标器械的文档"
) / "2026年医疗设备采购项目（第一批医疗设备）招标文件（2026022702）.docx"
DOCX_FILE_SUFFIX = ".docx"
LOCAL_FILE_COPY_CHUNK_BYTES = 1024 * 1024
TEST_ARTIFACT_PREFIX = "docx-title-console-test"
OUTPUT_SEPARATOR_CHARACTER = "="
OUTPUT_SEPARATOR_WIDTH = 60


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) != "1",
        reason="Set RUN_INTEGRATION_TESTS=1 to run the real DOCX parser test.",
    ),
]


class _LocalReadOnlyStorage:
    """向生产解析器提供本地 DOCX，并丢弃测试生成的 JSON 产物。"""

    def __init__(self, source_path: Path) -> None:
        self._source_path = source_path
        self._object_key = str(source_path)

    async def download_to(
        self,
        object_key: str,
        destination: BinaryIO,
    ) -> None:
        """以固定缓冲区读取文件，避免大型 DOCX 被一次性载入内存。"""
        if object_key != self._object_key:
            raise ValueError("parser requested an unexpected local object key")
        with self._source_path.open("rb") as source:
            shutil.copyfileobj(
                source,
                destination,
                length=LOCAL_FILE_COPY_CHUNK_BYTES,
            )

    async def put_json(self, object_key: str, payload: object) -> str:
        """解析结果已由返回值持有，测试不重复写入派生 JSON。"""
        del payload
        return object_key


class TestDocxTitleConsole:
    """真实解析指定医疗设备招标 DOCX，并输出全部 TITLE 块文本。"""

    @pytest.mark.asyncio
    async def test_parse_docx_and_print_titles(self) -> None:
        """标题必须非空，并严格按照 DocumentIR 中的文档顺序输出。"""
        document_path = _required_docx_path()
        storage = _LocalReadOnlyStorage(document_path)
        document = _build_document(document_path)

        # 直接调用项目生产解析器，测试不模拟标题样式、标题文本或 DocumentIR。
        artifacts = await DocxDocumentParser(
            storage=storage,
            artifact_prefix=TEST_ARTIFACT_PREFIX,
        ).parse(document)
        titles = _title_blocks(artifacts.document_ir.pages)

        _print_separator()
        _print("DOCX 解析后的全部标题文本")
        _print_separator()
        for title in titles:
            _print(title.text)

        assert titles, "DOCX 解析成功，但项目未识别出任何 TITLE 标题块"
        assert all(title.text.strip() for title in titles)


def _required_docx_path() -> Path:
    """取得默认或环境变量指定的 DOCX，并在解析前完成边界校验。"""
    raw_path = os.getenv(DOCUMENT_PATH_ENVIRONMENT_VARIABLE)
    document_path = Path(raw_path) if raw_path else DEFAULT_DOCUMENT_PATH
    resolved_path = document_path.expanduser().resolve()
    if not resolved_path.is_file():
        pytest.fail(f"测试 DOCX 不存在: {resolved_path}")
    if resolved_path.suffix.casefold() != DOCX_FILE_SUFFIX:
        pytest.fail(f"{DOCUMENT_PATH_ENVIRONMENT_VARIABLE} 必须指向 DOCX 文件")
    return resolved_path


def _build_document(document_path: Path) -> OriDocument:
    """构造满足生产解析端口的不可变文档快照。"""
    return OriDocument(
        id=uuid5(NAMESPACE_URL, document_path.as_uri()),
        file_name=document_path.name,
        file_format=DocumentFormat.DOCX,
        file_hash=_sha256(document_path),
        version=1,
        upload_date=datetime.now(UTC),
        page_count=None,
        object_key=str(document_path),
    )


def _sha256(document_path: Path) -> str:
    """流式计算源文档哈希，保持测试文档元数据与真实文件一致。"""
    digest = hashlib.sha256()
    with document_path.open("rb") as source:
        while chunk := source.read(LOCAL_FILE_COPY_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _title_blocks(pages: tuple[DocumentPage, ...]) -> tuple[DocumentBlock, ...]:
    """选择全部 TITLE 块，不把目录或普通正文混入输出。"""
    return tuple(
        block
        for page in pages
        for block in page.blocks
        if block.type is DocumentBlockType.TITLE
    )


def _print_separator() -> None:
    """输出固定宽度分隔线，便于从 pytest 日志中定位标题列表。"""
    _print(OUTPUT_SEPARATOR_CHARACTER * OUTPUT_SEPARATOR_WIDTH)


def _print(text: str) -> None:
    """立即刷新控制台，避免测试结束后才显示诊断结果。"""
    print(text, flush=True)
