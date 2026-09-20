from __future__ import annotations

from app.business.bid_parsing.tender_device_library import TenderTableVisualRouter
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    TableLayoutKind,
)
from app.domain.ori_document import DocumentFormat


def _table(text: str, layout: TableLayoutKind | None = None) -> DocumentBlock:
    return DocumentBlock(
        id="table-1",
        type=DocumentBlockType.TABLE,
        text=text,
        table_layout=layout,
        source=DocumentBlockSource(artifact="source", source_pointer="/table[1]"),
    )


def test_docx_only_uses_text_path_for_explicitly_simple_tables() -> None:
    router = TenderTableVisualRouter()

    assert router.requires_vision(
        _table("| 设备 | 参数 |\n| 监护仪 | 心率 |", TableLayoutKind.SIMPLE),
        DocumentFormat.DOCX,
    ) is False
    assert router.requires_vision(
        _table("| 设备 | 参数 |", TableLayoutKind.COMPLEX), DocumentFormat.DOCX
    ) is True
    assert router.requires_vision(_table("| 设备 | 参数 |"), DocumentFormat.DOCX) is True


def test_pdf_merged_or_unparseable_tables_use_vision() -> None:
    router = TenderTableVisualRouter()

    assert router.requires_vision(
        _table('<table><tr><td colspan="2">监护仪</td></tr></table>'),
        DocumentFormat.PDF,
    ) is True
    assert router.requires_vision(_table("设备 | 参数\n监护仪"), DocumentFormat.PDF) is True
    assert router.requires_vision(_table(""), DocumentFormat.PDF) is True
    assert router.requires_vision(
        _table("| 设备 | 参数 |\n| 监护仪 | 心率 |"), DocumentFormat.PDF
    ) is False
