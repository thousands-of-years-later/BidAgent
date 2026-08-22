from __future__ import annotations

import re
import unicodedata
from typing import Final

from app.business.bid_parsing.tender_section_catalog import (
    TenderSectionCatalogExtractor,
)
from app.domain.bid_document_section import TenderTopLevelSection
from app.domain.docx_pagination import DocxPaginationEvidence
from app.shared.constants import DOCX_DIRECTORY_MARKER_MAX_VISIBLE_CHARACTERS


DOCX_DIRECTORY_MARKER: Final = "目录"
PAGE_LABEL_ONLY_PATTERN: Final = re.compile(
    r"^(?:第)?(?:\d+|[IVXLCDM]+|[一二三四五六七八九十百零〇]+)(?:页)?$",
    re.IGNORECASE,
)


class DocxTenderDirectoryFallbackExtractor:
    """当前目录规则返回空时，按本地有序正文行捕获 DOCX 目录候选。"""

    def extract(
        self,
        evidence: DocxPaginationEvidence,
    ) -> tuple[TenderTopLevelSection, ...]:
        """从前 3000 字符的独立“目录”标记开始，记录到首条目录再次出现。

        DOCX 经常不保存 Word 自动分页节点，因此分页可靠性只保留为诊断
        证据。字符窗口只限制标记位置，不限制后续目录候选的读取范围。
        """
        marker_position = self._directory_marker_position(evidence)
        if marker_position is None:
            return ()

        candidates: list[TenderTopLevelSection] = []
        first_candidate_key: str | None = None
        for line in evidence.lines[marker_position + 1 :]:
            if self._marker_key(line.text) == DOCX_DIRECTORY_MARKER:
                # 跨页目录可能重复打印“目录”页眉；该标记不是目录条目。
                continue
            candidate = TenderSectionCatalogExtractor.parse_candidate_line(
                line.text,
                line.source_pointer,
            )
            if candidate is None:
                if self._is_ignorable_line(line.text):
                    continue
                # 有语义但无法拆出章节标识的行不能静默丢弃，否则发送给
                # LLM 的目录将不完整。
                return ()

            candidate_key = self._candidate_key(candidate)
            if first_candidate_key is None:
                first_candidate_key = candidate_key
                candidates.append(candidate)
                continue
            if candidate_key == first_candidate_key:
                return tuple(candidates)
            candidates.append(candidate)

        # 没有再次遇到第一条目录，无法证明后续正文未混入目录。
        return ()

    @classmethod
    def _directory_marker_position(
        cls,
        evidence: DocxPaginationEvidence,
    ) -> int | None:
        for position, line in enumerate(evidence.lines):
            if (
                line.character_end_offset
                > DOCX_DIRECTORY_MARKER_MAX_VISIBLE_CHARACTERS
            ):
                break
            if cls._marker_key(line.text) == DOCX_DIRECTORY_MARKER:
                return position
        return None

    @staticmethod
    def _marker_key(text: str) -> str:
        normalized = unicodedata.normalize("NFKC", text).casefold()
        return "".join(
            character
            for character in normalized
            if not character.isspace()
            and not unicodedata.category(character).startswith(("P", "S"))
        )

    @classmethod
    def _is_ignorable_line(cls, text: str) -> bool:
        semantic_text = cls._marker_key(text)
        return not semantic_text or PAGE_LABEL_ONLY_PATTERN.fullmatch(
            semantic_text
        ) is not None

    @classmethod
    def _candidate_key(cls, candidate: TenderTopLevelSection) -> str:
        return cls._marker_key(f"{candidate.identifier}{candidate.title}")
