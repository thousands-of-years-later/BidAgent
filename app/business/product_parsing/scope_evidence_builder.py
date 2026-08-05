from __future__ import annotations

import re
import unicodedata

from pydantic import BaseModel, ConfigDict

from app.agents.product_scope_output_schemas import EvidenceCandidate
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
    DocumentPaginationKind,
)


INDEX_TARGET_PAGE_PATTERN = re.compile(r"(?:\.{2,}|\s)(\d+)\s*$", re.MULTILINE)
STATIC_HEADING_WHITESPACE_PATTERN = re.compile(r"\s+")
STATIC_HEADING_NUMBER_PATTERN = re.compile(
    r"^(?P<numbering>(?:\d+|[A-Z])(?:\.\d+)*)(?:[.、])?",
    re.IGNORECASE,
)
FIRST_WINDOW_POSITION = 1
MIN_STATIC_HEADING_IDENTITY_CHARACTERS = 2


class ScopeEvidence(BaseModel):
    """LLM 提取调用所需的文本及其完整证据块集合。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    heading: str
    content: str
    block_ids: tuple[str, ...]
    target_physical_pages: tuple[int, ...] = ()


class ScopeEvidenceBuilder:
    """以确定性规则构建标题章节和目录目标页证据。"""

    def __init__(self, document: DocumentIR) -> None:
        self._document = document
        self._blocks_by_id = {
            block.id: block
            for page in document.pages
            for block in page.blocks
        }

    def collect_candidates(
        self,
        *,
        first_page_number: int,
        last_page_number: int,
    ) -> list[EvidenceCandidate]:
        """收集闭区间物理页窗口内的全部标题和 MinerU 目录块。

        每次 LLM 调用只能处理此前尚未提交的页区间。例如第二阶段传入
        ``11`` 至 ``20``，不能再把第 1 至 10 页的候选重复发送给 LLM。
        """
        if self._document.pagination_kind is not DocumentPaginationKind.PHYSICAL:
            raise ValueError("physical page candidates require physical pagination")
        self._validate_candidate_range(
            first_position=first_page_number,
            last_position=last_page_number,
            range_name="physical page window",
        )
        candidates: list[EvidenceCandidate] = []
        page_count = self._document.page_count
        if page_count is None:
            raise ValueError("physical pagination must provide a page count")
        # 物理分页已经保证 pages 按物理页连续排序；文档不足窗口上限时仅扫描
        # 实际存在的尾页，仍保持窗口的下界语义不变。
        effective_last_page_number = min(last_page_number, page_count)
        start_index = first_page_number - FIRST_WINDOW_POSITION
        for page in self._document.pages[start_index:effective_last_page_number]:
            for block in page.blocks:
                if block.type not in {
                    DocumentBlockType.TITLE,
                    DocumentBlockType.INDEX,
                }:
                    continue
                candidates.append(
                    EvidenceCandidate(
                        block_id=block.id,
                        block_type=block.type,
                        text=block.text,
                        physical_page_number=page.physical_page_number,
                        document_order=page.document_order,
                        level=block.level,
                    )
                )
        return candidates

    def collect_candidates_for_structure_range(
        self,
        *,
        first_structure_number: int,
        last_structure_number: int,
    ) -> list[EvidenceCandidate]:
        """按文档顺序收集闭区间内的 DOCX 目录项和正文标题。

        DOCX 没有可信物理页，因此把 ``INDEX`` 与 ``TITLE`` 统一视为结构候选，
        按其在文档中的出现顺序从 1 开始编号。调用方传入互不重叠的闭区间，
        可保证每次 LLM 调用只接收当前窗口的候选且不会重复发送。
        """
        if self._document.pagination_kind is not DocumentPaginationKind.STRUCTURAL:
            raise ValueError("structural candidates require structural pagination")
        self._validate_candidate_range(
            first_position=first_structure_number,
            last_position=last_structure_number,
            range_name="structural candidate range",
        )
        candidates: list[EvidenceCandidate] = []
        structure_position = 0
        for page in self._document.pages:
            for block in page.blocks:
                if block.type not in {
                    DocumentBlockType.INDEX,
                    DocumentBlockType.TITLE,
                }:
                    continue
                structure_position += 1
                if structure_position > last_structure_number:
                    return candidates
                if structure_position >= first_structure_number:
                    candidates.append(self._candidate(block, page))
        return candidates

    def has_more_structural_candidates(self, structure_limit: int) -> bool:
        """判断结构窗口外是否还有目录项或标题，避免无意义重复调用 LLM。"""
        if self._document.pagination_kind is not DocumentPaginationKind.STRUCTURAL:
            raise ValueError("structural candidate count requires structural pagination")
        candidate_count = sum(
            1
            for page in self._document.pages
            for block in page.blocks
            if block.type in {DocumentBlockType.INDEX, DocumentBlockType.TITLE}
        )
        return candidate_count > structure_limit

    def build_title_evidence(self, block_id: str) -> ScopeEvidence:
        """取得标题到下一个同级或更高级标题之前的正文。"""
        heading = self._require_block(block_id, DocumentBlockType.TITLE)
        flattened = [
            block for page in self._document.pages for block in page.blocks
        ]
        start_index = next(
            index for index, block in enumerate(flattened) if block.id == block_id
        )
        evidence_blocks = [heading]
        for block in flattened[start_index + 1 :]:
            if block.type is DocumentBlockType.TITLE and (
                block.level or 1
            ) <= (heading.level or 1):
                break
            if block.type is not DocumentBlockType.PAGE_NUMBER:
                evidence_blocks.append(block)
        content = "\n".join(
            block.text for block in evidence_blocks[1:] if block.text
        )
        return ScopeEvidence(
            heading=heading.text,
            content=content,
            block_ids=tuple(block.id for block in evidence_blocks),
        )

    def build_index_evidence(self, block_id: str) -> ScopeEvidence:
        """用印刷页码的唯一映射取得目录项对应的 PDF 物理页内容。"""
        index_block = self._require_block(block_id, DocumentBlockType.INDEX)
        if self._document.pagination_kind is DocumentPaginationKind.STRUCTURAL:
            return self._build_docx_index_evidence(index_block)
        printed_targets = tuple(INDEX_TARGET_PAGE_PATTERN.findall(index_block.text))
        if not printed_targets:
            raise ValueError("index does not contain a target printed page")

        physical_pages: list[int] = []
        for printed_target in printed_targets:
            matches = [
                page.physical_page_number
                for page in self._document.pages
                if page.printed_page_label == printed_target
            ]
            if len(matches) != 1:
                raise ValueError("printed page must have a unique physical mapping")
            if matches[0] not in physical_pages:
                physical_pages.append(matches[0])

        target_blocks = [
            block
            for page in self._document.pages
            if page.physical_page_number in physical_pages
            for block in page.blocks
            if block.type is not DocumentBlockType.PAGE_NUMBER
        ]
        return ScopeEvidence(
            heading=index_block.text,
            content="\n".join(block.text for block in target_blocks if block.text),
            block_ids=(index_block.id, *(block.id for block in target_blocks)),
            target_physical_pages=tuple(physical_pages),
        )

    def _build_docx_index_evidence(self, index_block: DocumentBlock) -> ScopeEvidence:
        target_bookmark = index_block.target_bookmark
        if target_bookmark:
            matches = [
                block
                for page in self._document.pages
                for block in page.blocks
                if target_bookmark in block.source.bookmark_names
            ]
            if len(matches) != 1:
                raise ValueError("DOCX bookmark must map to exactly one content block")
            target = matches[0]
            if target.type is not DocumentBlockType.TITLE:
                raise ValueError("DOCX bookmark target must be a title")
        else:
            target = self._static_docx_title_target(index_block)
        title_evidence = self.build_title_evidence(target.id)
        return ScopeEvidence(
            heading=index_block.text,
            content=title_evidence.content,
            block_ids=(index_block.id, *title_evidence.block_ids),
        )

    def _static_docx_title_target(
        self,
        index_block: DocumentBlock,
    ) -> DocumentBlock:
        """为无书签静态目录寻找后文唯一标题，不使用语义猜测或页码推断。"""
        flattened = [
            block for page in self._document.pages for block in page.blocks
        ]
        index_position = next(
            position
            for position, block in enumerate(flattened)
            if block.id == index_block.id
        )
        titles = [
            block
            for block in flattened[index_position + 1 :]
            if block.type is DocumentBlockType.TITLE
        ]
        index_identity = self._static_heading_identity(index_block.text)
        exact_matches = [
            title
            for title in titles
            if self._static_heading_identity(title.text) == index_identity
        ]
        if len(exact_matches) == 1:
            return exact_matches[0]
        if exact_matches:
            raise ValueError("static index must map to exactly one title")

        prefix_matches = [
            title
            for title in titles
            if len(index_identity) >= MIN_STATIC_HEADING_IDENTITY_CHARACTERS
            and self._static_heading_identity(title.text).startswith(index_identity)
        ]
        if len(prefix_matches) == 1:
            return prefix_matches[0]
        if prefix_matches:
            raise ValueError("static index must map to exactly one title")

        index_without_number = self._static_heading_identity(
            index_block.text,
            strip_number=True,
        )
        number_agnostic_matches = [
            title
            for title in titles
            if len(index_without_number) >= MIN_STATIC_HEADING_IDENTITY_CHARACTERS
            and self._static_heading_identity(title.text, strip_number=True)
            == index_without_number
        ]
        if len(number_agnostic_matches) != 1:
            raise ValueError("static index must map to exactly one title")
        return number_agnostic_matches[0]

    @staticmethod
    def _static_heading_identity(
        text: str,
        *,
        strip_number: bool = False,
    ) -> str:
        normalized = unicodedata.normalize("NFKC", text).casefold()
        collapsed = STATIC_HEADING_WHITESPACE_PATTERN.sub("", normalized)
        number_match = STATIC_HEADING_NUMBER_PATTERN.match(collapsed)
        if number_match is None:
            return collapsed
        remainder = collapsed[number_match.end() :]
        if strip_number:
            return remainder
        numbering = number_match.group("numbering").replace(".", "")
        return f"{numbering}{remainder}"

    @staticmethod
    def _candidate(
        block: DocumentBlock,
        page: DocumentPage,
    ) -> EvidenceCandidate:
        return EvidenceCandidate(
            block_id=block.id,
            block_type=block.type,
            text=block.text,
            physical_page_number=page.physical_page_number,
            document_order=page.document_order,
            level=block.level,
        )

    @staticmethod
    def _validate_candidate_range(
        *,
        first_position: int,
        last_position: int,
        range_name: str,
    ) -> None:
        """拒绝零、负数或反向区间，避免错误配置造成候选遗漏。"""
        if (
            first_position < FIRST_WINDOW_POSITION
            or last_position < first_position
        ):
            raise ValueError(f"invalid {range_name}")

    def _require_block(
        self,
        block_id: str,
        expected_type: DocumentBlockType,
    ) -> DocumentBlock:
        block = self._blocks_by_id.get(block_id)
        if block is None:
            raise ValueError("evidence block does not exist")
        if block.type is not expected_type:
            raise ValueError(f"evidence block must be {expected_type.value}")
        return block
