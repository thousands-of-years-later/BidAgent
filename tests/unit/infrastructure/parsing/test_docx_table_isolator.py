from __future__ import annotations

from io import BytesIO

import pytest
from docx import Document

from app.infrastructure.parsing.docx_ooxml_extractor import DocxOOXMLExtractor
from app.infrastructure.parsing.docx_table_isolator import (
    DocxTableIsolator,
    DocxTableLocator,
)


def _source_with_two_tables() -> tuple[bytes, object]:
    document = Document()
    document.add_paragraph("不应出现在隔离文档中的前言")
    first = document.add_table(rows=1, cols=1)
    first.cell(0, 0).text = "第一张表"
    document.add_paragraph("两张表之间的正文")
    second = document.add_table(rows=2, cols=2)
    second.cell(0, 0).merge(second.cell(0, 1)).text = "第二张表"
    second.cell(1, 0).text = "设备"
    second.cell(1, 1).text = "参数"
    document.add_paragraph("不应出现在隔离文档中的后文")
    stream = BytesIO()
    document.save(stream)
    source = stream.getvalue()
    blocks = DocxOOXMLExtractor().extract(BytesIO(source)).blocks
    return source, next(block for block in blocks if "第二张表" in block.text)


def test_locator_resolves_exact_original_table_and_isolator_keeps_only_it() -> None:
    source, block = _source_with_two_tables()

    located = DocxTableLocator().locate(source, block)
    isolated = DocxTableIsolator().isolate(source, block)
    result = Document(BytesIO(isolated))

    assert located.text == block.text
    assert len(result.tables) == 1
    assert result.tables[0].cell(0, 0).text == "第二张表"
    assert len(result.paragraphs) == 0
    assert "第一张表" not in " ".join(cell.text for row in result.tables[0].rows for cell in row.cells)


def test_locator_rejects_stale_or_forged_ooxml_path() -> None:
    source, block = _source_with_two_tables()
    stale = block.model_copy(
        update={
            "source": block.source.model_copy(
                update={"source_pointer": "/w:document[1]/w:body[1]/w:tbl[99]"}
            )
        }
    )

    with pytest.raises(ValueError, match="table location"):
        DocxTableLocator().locate(source, stale)


def test_locator_rejects_table_text_mismatch() -> None:
    source, block = _source_with_two_tables()
    changed = block.model_copy(update={"text": "另一张表"})

    with pytest.raises(ValueError, match="table content"):
        DocxTableLocator().locate(source, changed)
