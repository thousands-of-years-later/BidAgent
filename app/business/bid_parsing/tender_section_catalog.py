from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from typing import Final

from app.domain.bid_document_section import TenderTopLevelSection
from app.domain.document_ir import (
    DocumentBlockType,
    DocumentIR,
    DocumentPaginationKind,
)
from app.shared.constants import (
    PDF_DIRECTORY_MAX_PHYSICAL_PAGE_NUMBER,
    PDF_DIRECTORY_MIN_PHYSICAL_PAGE_NUMBER,
)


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
# TITLE 不是解析器确认的真实目录。只有命中用户明确允许的三个语义单位，
# 才能在真实目录为空时复用目录候选契约交给 LLM 判断。
TITLE_CANDIDATE_SEMANTIC_UNITS: Final = ("部分", "章", "节")
TITLE_CANDIDATE_UNIT_PATTERN: Final = "|".join(
    re.escape(unit) for unit in TITLE_CANDIDATE_SEMANTIC_UNITS
)
TITLE_CANDIDATE_IDENTIFIER_PATTERN: Final = re.compile(
    rf"(?P<identifier>第\s*[零〇一二三四五六七八九十百千万两\d]+\s*"
    rf"(?P<unit>{TITLE_CANDIDATE_UNIT_PATTERN}))"
    rf"(?:\s*[:：、.．-]?\s*)(?P<title>.+)$",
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
    """从可信目录或正文标题中提取带可分离原文标识的章节候选。"""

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
        """从解析器明确标记的可信目录块中提取最顶层章节。

        ``PHYSICAL`` 分页在当前统一契约中只用于 PDF。PDF 的 INDEX 仅信任
        文件开头三个物理页；页码缺失或位于后续正文的 INDEX 不进入目录。
        DOCX 使用 ``STRUCTURAL`` 分页，因此保留其现有完整结构目录行为。
        """
        maximum_physical_page_number = (
            PDF_DIRECTORY_MAX_PHYSICAL_PAGE_NUMBER
            if document.pagination_kind is DocumentPaginationKind.PHYSICAL
            else None
        )
        return self._extract_block_type(
            document,
            DocumentBlockType.INDEX,
            maximum_physical_page_number=maximum_physical_page_number,
        )

    def extract_body_titles(
        self,
        document: DocumentIR,
    ) -> tuple[TenderTopLevelSection, ...]:
        """从解析器 TITLE 中提取仅供 LLM 判断的末级候选。

        本方法只读取解析器已经判定为 ``TITLE`` 的结构块。普通正文、列表、
        表格和目录块即使文本形似章节标题也不会进入候选。TITLE 本身不是
        真实目录，因此不执行目录顶层筛选；只保留文本中包含“第 x 章”、
        “第 x 部分”或“第 x 节”且能分离非空标题名称的条目，并按原文顺序
        复用目录候选结构交给 LLM，禁止生成临时编号。
        """
        entries: list[_ParsedIndexEntry] = []
        for page in document.pages:
            for block in page.blocks:
                if block.type is not DocumentBlockType.TITLE:
                    continue
                for raw_line in block.text.splitlines():
                    entry = self._parse_title_candidate_line(
                        raw_line,
                        block.id,
                        block.level,
                    )
                    if entry is not None:
                        entries.append(entry)
        return self._deduplicate(entries)

    def extract_all_body_titles(
        self,
        document: DocumentIR,
    ) -> tuple[TenderTopLevelSection, ...]:
        """兼容既有调用，按统一 TITLE 业务规则返回全部允许候选。

        PDF 与 DOCX 的 TITLE 都不是实际目录，现已使用同一过滤规则。保留
        本方法只为避免已有内部调用在迁移期间发生契约中断。
        """
        return self.extract_body_titles(document)

    def _extract_block_type(
        self,
        document: DocumentIR,
        block_type: DocumentBlockType,
        *,
        maximum_physical_page_number: int | None = None,
    ) -> tuple[TenderTopLevelSection, ...]:
        """按块类型和页范围复用真实目录解析及确定性去重规则。"""
        entries: list[_ParsedIndexEntry] = []
        for page in document.pages:
            if maximum_physical_page_number is not None and (
                page.physical_page_number is None
                or page.physical_page_number
                < PDF_DIRECTORY_MIN_PHYSICAL_PAGE_NUMBER
                or page.physical_page_number > maximum_physical_page_number
            ):
                # PDF 目录页范围属于业务可信度边界。保留 DocumentIR 原始块，
                # 只阻止不可信 INDEX 进入目录候选和下游 LLM。
                continue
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

    @classmethod
    def _parse_title_candidate_line(
        cls,
        raw_line: str,
        source_block_id: str,
        explicit_level: int | None,
    ) -> _ParsedIndexEntry | None:
        """解析 TITLE 专用候选，不复用真实目录允许的宽泛编号语法。"""
        normalized = unicodedata.normalize("NFKC", html.unescape(raw_line)).strip()
        if not normalized:
            return None
        without_page = PAGE_SUFFIX_PATTERN.sub("", normalized).strip()
        if not without_page:
            return None

        # 用户要求的是“包含”，因此不限定标识必须位于 TITLE 开头；前置的
        # “附件”等说明不作为章节名称发送，章节名称从命中标识之后提取。
        match = TITLE_CANDIDATE_IDENTIFIER_PATTERN.search(without_page)
        if match is None:
            return None
        return cls._entry_from_match(
            match,
            source_block_id,
            explicit_level,
            semantic_rank=SEMANTIC_UNIT_RANK[match.group("unit")],
            numeric_depth=1,
        )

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
