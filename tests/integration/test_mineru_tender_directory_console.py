"""使用项目现有 MinerU 链路解析指定 PDF，并打印前三页可信目录。

本测试直接复用生产代码中的 ``MinerUApiClient``、
``MinerUDocumentIRNormalizer`` 和 ``TenderSectionCatalogExtractor``，验证 PDF
只有物理页 1–3 的 INDEX 能进入目录；后续正文中的 INDEX 误分类必须被忽略。
测试不访问 PostgreSQL、MinIO 或 DeepSeek，也不保存 MinerU 原始解析产物。
执行测试会把本地 PDF 上传到官方 MinerU，并创建一次真实的远程解析任务。

用法::

    $env:RUN_INTEGRATION_TESTS="1"
    $env:MINERU_DIRECTORY_TEST_PDF="D:\\测试文档\\包含招标器械的文档\\2026年医疗设备采购项目（第一批医疗设备）招标文件（2026022702）.pdf"
    $env:PYTHONIOENCODING="utf-8"
    .\\.venv\\Scripts\\python.exe -m pytest `
        tests/integration/test_mineru_tender_directory_console.py -s -v --no-cov

未设置 ``MINERU_DIRECTORY_TEST_PDF`` 时使用本次指定的默认测试文档；未显式
启用集成测试时自动跳过，避免日常测试意外创建远程解析任务。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.business.bid_parsing.tender_section_catalog import (
    TenderSectionCatalogExtractor,
)
from app.domain.document_ir import DocumentBlockType
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_ir_normalizer import (
    MinerUDocumentIRNormalizer,
)
from app.shared.config import Settings, get_settings
from app.shared.constants import (
    PDF_DIRECTORY_MAX_PHYSICAL_PAGE_NUMBER,
    PDF_DIRECTORY_MIN_PHYSICAL_PAGE_NUMBER,
)


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
DOCUMENT_PATH_ENVIRONMENT_VARIABLE = "MINERU_DIRECTORY_TEST_PDF"
DEFAULT_DOCUMENT_PATH = Path(
    r"D:\测试文档\包含招标器械的文档"
) / "2026年医疗设备采购项目（第一批医疗设备）招标文件（2026022702）.pdf"
TEST_DOCUMENT_ID = "mineru-tender-directory-console-test"
PDF_FILE_SUFFIX = ".pdf"
OUTPUT_SEPARATOR_CHARACTER = "="
OUTPUT_SEPARATOR_WIDTH = 60
KNOWN_LATE_FALSE_INDEX_IDENTIFIERS = frozenset({"2.17", "2.18"})


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) != "1",
        reason="Set RUN_INTEGRATION_TESTS=1 to run the real MinerU test.",
    ),
]


class TestMinerUTenderDirectoryConsole:
    """真实解析指定医疗设备招标 PDF，并输出 MinerU 顶层目录。"""

    @pytest.mark.asyncio
    async def test_parse_pdf_and_print_directory(self) -> None:
        """验证 PDF 可解析，且可信目录不会包含正文后部 INDEX 误分类。"""
        document_path = _required_pdf_path()
        settings = get_settings()
        if settings.mineru_api_token is None:
            pytest.skip(".env 未配置 MINERU_API_TOKEN，无法调用真实 MinerU")

        client = _build_mineru_client(settings)
        # 直接以二进制流调用项目现有官方 MinerU 客户端；客户端负责显式超时、
        # 有界重试、结果大小限制和远端错误脱敏，测试不重复实现网络策略。
        with document_path.open("rb") as source:
            result = await client.parse_pdf(document_path.name, source)

        document_ir = MinerUDocumentIRNormalizer().normalize(
            document_id=TEST_DOCUMENT_ID,
            middle_json=result.middle_json,
            content_list=result.content_list,
            parser_version=result.parser_version,
            parser_backend=result.parser_backend,
        )
        directory = TenderSectionCatalogExtractor().extract(document_ir)
        trusted_index_block_ids = {
            block.id
            for page in document_ir.pages
            if page.physical_page_number is not None
            and PDF_DIRECTORY_MIN_PHYSICAL_PAGE_NUMBER
            <= page.physical_page_number
            <= PDF_DIRECTORY_MAX_PHYSICAL_PAGE_NUMBER
            for block in page.blocks
            if block.type is DocumentBlockType.INDEX
        }
        ignored_late_index_count = sum(
            1
            for page in document_ir.pages
            if page.physical_page_number is not None
            and page.physical_page_number > PDF_DIRECTORY_MAX_PHYSICAL_PAGE_NUMBER
            for block in page.blocks
            if block.type is DocumentBlockType.INDEX
        )

        _print_separator()
        _print("MinerU 解析结果")
        _print_separator()
        _print(f"文档：{document_path.name}")
        _print(f"物理页数：{document_ir.page_count}")
        _print(f"前三页可信顶层目录数量：{len(directory)}")
        _print(f"已忽略的后续 INDEX 块数量：{ignored_late_index_count}")
        _print("")
        _print_separator()
        _print("解析后的顶层目录")
        _print_separator()
        if directory:
            for section in directory:
                _print(f"{section.identifier} {section.title}")
        else:
            _print("（PDF 前3物理页未生成可提取的 INDEX 顶层目录）")

        assert document_ir.page_count > 0
        assert all(
            section.source_block_id in trusted_index_block_ids for section in directory
        )
        assert KNOWN_LATE_FALSE_INDEX_IDENTIFIERS.isdisjoint(
            section.identifier for section in directory
        )


def _required_pdf_path() -> Path:
    """取得默认或环境变量指定的 PDF，并在远程调用前完成本地校验。"""
    raw_path = os.getenv(DOCUMENT_PATH_ENVIRONMENT_VARIABLE)
    document_path = Path(raw_path) if raw_path else DEFAULT_DOCUMENT_PATH
    resolved_path = document_path.expanduser().resolve()
    if not resolved_path.is_file():
        pytest.fail(f"测试 PDF 不存在: {resolved_path}")
    if resolved_path.suffix.casefold() != PDF_FILE_SUFFIX:
        pytest.fail(f"{DOCUMENT_PATH_ENVIRONMENT_VARIABLE} 必须指向 PDF 文件")
    return resolved_path


def _build_mineru_client(settings: Settings) -> MinerUApiClient:
    """完全使用项目配置组装官方 MinerU 客户端，不在测试中硬编码网络参数。"""
    if settings.mineru_api_token is None:
        raise ValueError("MINERU_API_TOKEN must be configured")
    return MinerUApiClient(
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


def _print_separator() -> None:
    """输出固定宽度分隔线，便于从 pytest 日志中定位目录。"""
    _print(OUTPUT_SEPARATOR_CHARACTER * OUTPUT_SEPARATOR_WIDTH)


def _print(text: str) -> None:
    """立即刷新控制台，避免长时间远程测试结束时才显示诊断结果。"""
    print(text, flush=True)
