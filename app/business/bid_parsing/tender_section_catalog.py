from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from typing import Final

from app.domain.bid_document_section import TenderTopLevelSection
from app.domain.document_ir import DocumentBlockType, DocumentIR


WHITESPACE_PATTERN: Final = re.compile(r"\s+")
PAGE_SUFFIX_PATTERN: Final = re.compile(
    r"(?:\s*(?:\.{2,}|…+|·{2,}|\t)\s*|\s+)"
    r"(?:第\s*)?(?:\d+|[IVXLCDM]+|[一二三四五六七八九十百零〇]+)"
    r"(?:\s*页)?\s*$",
    re.IGNORECASE,
)
SEMANTIC_IDENTIFIER_PATTERN: Final = re.compile(
    r"^(?P<identifier>第\s*[零〇一二三四五六七八九十百千万两\d]+\s*"
    r"(?P<unit>编|篇|卷|部分|章|节))"
    r"(?:\s*[:：、.．-]?\s*)(?P<title>.+)$",
)
ARABIC_IDENTIFIER_PATTERN: Final = re.compile(
    r"^(?P<identifier>\d+(?:[.．]\d+)*)"
    r"(?:\s*[:：、.．-]\s*|\s+)(?P<title>.+)$",
)
CHINESE_ENUM_IDENTIFIER_PATTERN: Final = re.compile(
    r"^(?P<identifier>[一二三四五六七八九十百]+[、.．])"
    r"\s*(?P<title>.+)$",
)
ROMAN_IDENTIFIER_PATTERN: Final = re.compile(
    r"^(?P<identifier>[IVXLCDM]+[、.．]?)"
    r"(?:\s*[:：、.．-]\s*|\s+)(?P<title>.+)$",
    re.IGNORECASE,
)
SEMANTIC_UNIT_RANK: Final = {
    "编": 1,
    "篇": 1,
    "卷": 1,
    "部分": 1,
    "章": 2,
    "节": 3,
}


@dataclass(frozen=True, slots=True)
class _ParsedIndexEntry:
    section: TenderTopLevelSection
    explicit_level: int | None
    semantic_rank: int | None
    numeric_depth: int


class TenderSectionCatalogExtractor:
    """只依据目录证据，保守提取可分离标识的最顶层章节。"""

    @classmethod
    def parse_candidate_line(
        cls,
        raw_line: str,
        source_block_id: str,
        explicit_level: int | None = None,
    ) -> TenderTopLevelSection | None:
        """解析一行目录候选，但不执行顶层筛选，供 DOCX 兜底复用。"""
        entry = cls._parse_line(raw_line, source_block_id, explicit_level)
        return entry.section if entry is not None else None

    def extract(self, document: DocumentIR) -> tuple[TenderTopLevelSection, ...]:
        """从解析器明确标记的目录块中提取最顶层章节。"""
        return self._extract_block_type(document, DocumentBlockType.INDEX)

    def extract_body_titles(
        self,
        document: DocumentIR,
    ) -> tuple[TenderTopLevelSection, ...]:
        """从正文结构标题重建最后一级目录候选。

        本方法只读取解析器已经判定为 ``TITLE`` 的结构块。普通正文、列表、
        表格和目录块即使文本形似章节标题也不会进入候选，更不会被后续 LLM
        接收。标题仍须包含可从原文分离的章节编号，禁止生成临时编号。
        """
        return self._extract_block_type(document, DocumentBlockType.TITLE)

    def _extract_block_type(
        self,
        document: DocumentIR,
        block_type: DocumentBlockType,
    ) -> tuple[TenderTopLevelSection, ...]:
        """按指定结构块类型复用目录行解析、顶层筛选和去重规则。"""
        entries: list[_ParsedIndexEntry] = []
        for page in document.pages:
            for block in page.blocks:
                if block.type is not block_type:
                    continue
                for raw_line in block.text.splitlines():
                    entry = self._parse_line(raw_line, block.id, block.level)
                    if entry is not None:
                        entries.append(entry)
        if not entries:
            return ()

        top_level_entries = self._top_level(entries)
        if top_level_entries is None:
            return ()
        return self._deduplicate(top_level_entries)

    @classmethod
    def _parse_line(
        cls,
        raw_line: str,
        source_block_id: str,
        explicit_level: int | None,
    ) -> _ParsedIndexEntry | None:
        normalized = unicodedata.normalize("NFKC", html.unescape(raw_line)).strip()
        if not normalized:
            return None
        without_page = PAGE_SUFFIX_PATTERN.sub("", normalized).strip()
        if not without_page:
            return None

        semantic_match = SEMANTIC_IDENTIFIER_PATTERN.fullmatch(without_page)
        if semantic_match is not None:
            return cls._entry_from_match(
                semantic_match,
                source_block_id,
                explicit_level,
                semantic_rank=SEMANTIC_UNIT_RANK[semantic_match.group("unit")],
                numeric_depth=1,
            )

        arabic_match = ARABIC_IDENTIFIER_PATTERN.fullmatch(without_page)
        if arabic_match is not None:
            identifier = arabic_match.group("identifier")
            return cls._entry_from_match(
                arabic_match,
                source_block_id,
                explicit_level,
                semantic_rank=None,
                numeric_depth=identifier.replace("．", ".").count(".") + 1,
            )

        for pattern in (CHINESE_ENUM_IDENTIFIER_PATTERN, ROMAN_IDENTIFIER_PATTERN):
            match = pattern.fullmatch(without_page)
            if match is not None:
                return cls._entry_from_match(
                    match,
                    source_block_id,
                    explicit_level,
                    semantic_rank=None,
                    numeric_depth=1,
                )
        return None

    @staticmethod
    def _entry_from_match(
        match: re.Match[str],
        source_block_id: str,
        explicit_level: int | None,
        *,
        semantic_rank: int | None,
        numeric_depth: int,
    ) -> _ParsedIndexEntry | None:
        identifier = WHITESPACE_PATTERN.sub("", match.group("identifier")).strip()
        title = WHITESPACE_PATTERN.sub(" ", match.group("title")).strip()
        if not identifier or not title:
            return None
        return _ParsedIndexEntry(
            section=TenderTopLevelSection(
                identifier=identifier,
                title=title,
                source_block_id=source_block_id,
            ),
            explicit_level=explicit_level,
            semantic_rank=semantic_rank,
            numeric_depth=numeric_depth,
        )

    @staticmethod
    def _top_level(
        entries: list[_ParsedIndexEntry],
    ) -> list[_ParsedIndexEntry] | None:
        explicit_levels = [
            entry.explicit_level
            for entry in entries
            if entry.explicit_level is not None
        ]
        if explicit_levels:
            # 部分条目有目录级别而其他条目缺失时，无法证明缺失项不属于顶层。
            if len(explicit_levels) != len(entries):
                return None
            minimum_level = min(explicit_levels)
            return [entry for entry in entries if entry.explicit_level == minimum_level]

        semantic_entries = [entry for entry in entries if entry.semantic_rank is not None]
        if semantic_entries:
            minimum_rank = min(
                entry.semantic_rank
                for entry in semantic_entries
                if entry.semantic_rank is not None
            )
            return [
                entry for entry in semantic_entries if entry.semantic_rank == minimum_rank
            ]

        minimum_depth = min(entry.numeric_depth for entry in entries)
        return [entry for entry in entries if entry.numeric_depth == minimum_depth]

    @staticmethod
    def _deduplicate(
        entries: list[_ParsedIndexEntry],
    ) -> tuple[TenderTopLevelSection, ...]:
        sections: list[TenderTopLevelSection] = []
        seen: set[str] = set()
        for entry in entries:
            key = unicodedata.normalize("NFKC", entry.section.identifier).casefold()
            if key in seen:
                continue
            seen.add(key)
            sections.append(entry.section)
        return tuple(sections)
