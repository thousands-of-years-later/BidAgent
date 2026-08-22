from __future__ import annotations

from app.business.bid_parsing.docx_tender_directory_fallback import (
    DocxTenderDirectoryFallbackExtractor,
)
from app.domain.docx_pagination import DocxPageLine, DocxPaginationEvidence


def _evidence(
    *lines: tuple[int, str],
    pagination_reliable: bool = True,
) -> DocxPaginationEvidence:
    character_offset = 0
    page_lines: list[DocxPageLine] = []
    for position, (page_number, text) in enumerate(lines, start=1):
        character_start_offset = character_offset
        character_end_offset = character_start_offset + len(text)
        page_lines.append(
            DocxPageLine(
                physical_page_number=page_number,
                text=text,
                source_pointer=f"/line/{position}",
                character_start_offset=character_start_offset,
                character_end_offset=character_end_offset,
            )
        )
        # 测试证据与生产提取器使用相同口径：每个逻辑行额外计一个换行符。
        character_offset = character_end_offset + 1
    return DocxPaginationEvidence(
        lines=tuple(page_lines),
        pagination_reliable=pagination_reliable,
    )


def test_records_each_directory_line_until_first_entry_reappears() -> None:
    evidence = _evidence(
        (1, "招标文件"),
        (2, "目 录"),
        (2, "第一章 投标邀请 ........ 1"),
        (2, "第二章 投标人须知 …… 5"),
        (3, "第三章 招标内容与技术要求\t12"),
        (4, "第一章 投标邀请"),
        (4, "这里已经是正文，不得发送给 LLM"),
    )

    sections = DocxTenderDirectoryFallbackExtractor().extract(evidence)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第一章", "投标邀请"),
        ("第二章", "投标人须知"),
        ("第三章", "招标内容与技术要求"),
    ]
    assert [section.source_block_id for section in sections] == [
        "/line/3",
        "/line/4",
        "/line/5",
    ]


def test_keeps_identifier_and_title_numbers_while_ignoring_leader_page_number() -> None:
    evidence = _evidence(
        (1, "目录"),
        (1, "第1章 2026年度采购需求……12"),
        (2, "第2章 设备参数........18"),
        (3, "第1章 2026 年度采购需求"),
    )

    sections = DocxTenderDirectoryFallbackExtractor().extract(evidence)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第1章", "2026年度采购需求"),
        ("第2章", "设备参数"),
    ]


def test_skips_empty_punctuation_and_page_number_only_lines() -> None:
    evidence = _evidence(
        (1, "目录"),
        (1, "…… 1"),
        (1, "12"),
        (1, "第一部分 招标公告 …… 2"),
        (2, "第二部分 项目技术规范 10"),
        (3, "第一部分 招标公告"),
    )

    sections = DocxTenderDirectoryFallbackExtractor().extract(evidence)

    assert [section.identifier for section in sections] == [
        "第一部分",
        "第二部分",
    ]


def test_uses_marker_on_fourth_page_when_it_is_within_character_window() -> None:
    evidence = _evidence(
        (1, "封面"),
        (2, "公告"),
        (3, "须知"),
        (4, "目录"),
        (4, "第一章 招标公告 1"),
        (5, "第一章 招标公告"),
    )

    sections = DocxTenderDirectoryFallbackExtractor().extract(evidence)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第一章", "招标公告"),
    ]


def test_accepts_marker_wholly_ending_at_character_3000() -> None:
    evidence = _evidence(
        (1, "甲" * 2_997),
        (4, "目录"),
        # 标记后的目录内容可以位于第 3000 个字符之后。
        (4, "第一章 招标公告 1"),
        (5, "第二章 技术要求 3"),
        (6, "第一章 招标公告"),
    )

    sections = DocxTenderDirectoryFallbackExtractor().extract(evidence)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第一章", "招标公告"),
        ("第二章", "技术要求"),
    ]


def test_rejects_marker_crossing_character_3000_boundary() -> None:
    evidence = _evidence(
        (1, "甲" * 2_998),
        (1, "目录"),
        (1, "第一章 招标公告 1"),
        (2, "第一章 招标公告"),
    )

    assert DocxTenderDirectoryFallbackExtractor().extract(evidence) == ()


def test_rejects_marker_starting_after_character_3000() -> None:
    evidence = _evidence(
        (1, "甲" * 3_000),
        (1, "目录"),
        (1, "第一章 招标公告 1"),
        (2, "第一章 招标公告"),
    )

    assert DocxTenderDirectoryFallbackExtractor().extract(evidence) == ()


def test_requires_independent_directory_marker_line() -> None:
    evidence = _evidence(
        (1, "详细内容请参见目录"),
        (1, "第一章 招标公告 1"),
        (2, "第一章 招标公告"),
    )

    assert DocxTenderDirectoryFallbackExtractor().extract(evidence) == ()


def test_unreliable_pagination_still_applies_directory_rule() -> None:
    evidence = _evidence(
        (1, "封面"),
        (2, "目录"),
        (2, "第一章 招标公告"),
        (2, "第二章 招标货物技术参数、规格及要求"),
        (3, "第一章 招标公告"),
        (3, "正文不得发送给 LLM"),
        pagination_reliable=False,
    )

    sections = DocxTenderDirectoryFallbackExtractor().extract(evidence)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第一章", "招标公告"),
        ("第二章", "招标货物技术参数、规格及要求"),
    ]


def test_missing_repeated_first_entry_does_not_send_body_as_directory() -> None:
    evidence = _evidence(
        (1, "目录"),
        (1, "第一章 招标公告 1"),
        (2, "第二章 投标须知 3"),
        (3, "正文已经开始但首条标题没有重复"),
    )

    assert DocxTenderDirectoryFallbackExtractor().extract(evidence) == ()


def test_unparseable_semantic_line_rejects_incomplete_directory() -> None:
    evidence = _evidence(
        (1, "目录"),
        (1, "第一章 招标公告 1"),
        (1, "这一行没有可分离的章节标识"),
        (2, "第一章 招标公告"),
    )

    assert DocxTenderDirectoryFallbackExtractor().extract(evidence) == ()
