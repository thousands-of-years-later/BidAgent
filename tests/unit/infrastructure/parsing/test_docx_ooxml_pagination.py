from __future__ import annotations

import io
import zipfile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.infrastructure.parsing.docx_ooxml_extractor import DocxOOXMLExtractor


APP_PROPERTIES_MEMBER = "docProps/app.xml"


def _append_rendered_page_break(document: Document) -> None:
    paragraph = document.add_paragraph()
    run = paragraph.add_run()
    run._r.append(OxmlElement("w:lastRenderedPageBreak"))


def _save(document: Document) -> io.BytesIO:
    stream = io.BytesIO()
    document.save(stream)
    stream.seek(0)
    return stream


def _replace_declared_page_count(source: io.BytesIO, page_count: int) -> io.BytesIO:
    target = io.BytesIO()
    with zipfile.ZipFile(source) as input_archive, zipfile.ZipFile(
        target,
        mode="w",
    ) as output_archive:
        for info in input_archive.infolist():
            content = input_archive.read(info.filename)
            if info.filename == APP_PROPERTIES_MEMBER:
                start = content.index(b"<Pages>") + len(b"<Pages>")
                end = content.index(b"</Pages>")
                content = content[:start] + str(page_count).encode() + content[end:]
            output_archive.writestr(info, content)
    target.seek(0)
    return target


def test_extracts_lines_with_last_rendered_physical_page_numbers() -> None:
    document = Document()
    document.add_paragraph("封面")
    _append_rendered_page_break(document)
    document.add_paragraph("目录")
    document.add_paragraph("第一章 招标公告 …… 1")
    _append_rendered_page_break(document)
    document.add_paragraph("第一章 招标公告")

    evidence = DocxOOXMLExtractor().extract_paginated_lines(_save(document))

    assert evidence.pagination_reliable is True
    assert [
        (line.physical_page_number, line.text)
        for line in evidence.lines
    ] == [
        (1, "封面"),
        (2, "目录"),
        (2, "第一章 招标公告 …… 1"),
        (3, "第一章 招标公告"),
    ]
    assert evidence.lines[1].source_pointer.endswith("/w:p[3]")


def test_declared_pages_without_matching_break_positions_are_unreliable() -> None:
    document = Document()
    document.add_paragraph("目录")
    document.add_paragraph("第一章 招标公告 1")
    document.add_paragraph("第一章 招标公告")

    evidence = DocxOOXMLExtractor().extract_paginated_lines(
        _replace_declared_page_count(_save(document), 3)
    )

    assert evidence.pagination_reliable is False
    assert {line.physical_page_number for line in evidence.lines} == {1}


def test_more_than_three_declared_pages_without_rendered_breaks_is_unreliable() -> None:
    document = Document()
    document.add_paragraph("目录")
    document.add_paragraph("第一章 招标公告 1")
    document.add_paragraph("第一章 招标公告")

    evidence = DocxOOXMLExtractor().extract_paginated_lines(
        _replace_declared_page_count(_save(document), 4)
    )

    assert evidence.pagination_reliable is False


def test_preserves_tabs_and_manual_line_breaks_as_line_boundaries() -> None:
    document = Document()
    paragraph = document.add_paragraph()
    paragraph.add_run("第一章").add_tab()
    paragraph.add_run("招标公告").add_break()
    paragraph.add_run("第二章 投标须知")

    evidence = DocxOOXMLExtractor().extract_paginated_lines(_save(document))

    assert [line.text for line in evidence.lines] == [
        "第一章\t招标公告",
        "第二章 投标须知",
    ]


def test_tracks_visible_character_offsets_across_all_logical_lines() -> None:
    document = Document()
    document.add_paragraph(" 甲 ")
    document.add_paragraph("")
    paragraph = document.add_paragraph()
    paragraph.add_run().add_tab()
    paragraph.add_run("目录").add_break()
    paragraph.add_run("第二章")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "丙"
    table.cell(0, 1).text = "丁"

    evidence = DocxOOXMLExtractor().extract_paginated_lines(_save(document))

    assert [
        (
            line.text,
            line.character_start_offset,
            line.character_end_offset,
        )
        for line in evidence.lines
    ] == [
        ("甲", 1, 2),
        ("目录", 6, 8),
        ("第二章", 9, 12),
        ("丙 丁", 13, 16),
    ]


def test_manual_page_breaks_are_reliable_when_declared_page_count_matches() -> None:
    document = Document()
    document.add_paragraph("第一页")
    document.add_page_break()
    document.add_paragraph("第二页")
    document.add_page_break()
    document.add_paragraph("第三页")
    document.add_page_break()
    document.add_paragraph("第四页")

    evidence = DocxOOXMLExtractor().extract_paginated_lines(
        _replace_declared_page_count(_save(document), 4)
    )

    assert evidence.pagination_reliable is True
    assert [line.physical_page_number for line in evidence.lines] == [1, 2, 3, 4]


def test_page_break_before_is_used_when_rendered_breaks_are_absent() -> None:
    document = Document()
    document.add_paragraph("第一页")
    second_page = document.add_paragraph("第二页")
    page_break_before = OxmlElement("w:pageBreakBefore")
    page_break_before.set(qn("w:val"), "1")
    second_page._p.get_or_add_pPr().append(page_break_before)

    evidence = DocxOOXMLExtractor().extract_paginated_lines(
        _replace_declared_page_count(_save(document), 2)
    )

    assert evidence.pagination_reliable is True
    assert [line.physical_page_number for line in evidence.lines] == [1, 2]
