from __future__ import annotations

import re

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

    def collect_candidates(self, page_limit: int) -> list[EvidenceCandidate]:
        """收集指定物理页窗口内的全部标题和 MinerU 目录块。"""
        if self._document.pagination_kind is not DocumentPaginationKind.PHYSICAL:
            raise ValueError("physical page candidates require physical pagination")
        candidates: list[EvidenceCandidate] = []
        page_count = self._document.page_count
        if page_count is None:
            raise ValueError("physical pagination must provide a page count")
        effective_limit = min(page_limit, page_count)
        for page in self._document.pages[:effective_limit]:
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

    def collect_candidates_for_stage_title_limit(
        self,
        title_limit: int,
    ) -> list[EvidenceCandidate]:
        """DOCX 使用目录全文加前 N 个标题作为结构窗口，不伪造物理页。"""
        if self._document.pagination_kind is not DocumentPaginationKind.STRUCTURAL:
            raise ValueError("structural candidates require structural pagination")
        candidates: list[EvidenceCandidate] = []
        title_count = 0
        for page in self._document.pages:
            for block in page.blocks:
                if block.type is DocumentBlockType.INDEX:
                    candidates.append(self._candidate(block, page))
                elif block.type is DocumentBlockType.TITLE and title_count < title_limit:
                    candidates.append(self._candidate(block, page))
                    title_count += 1
        return candidates

    def has_more_structural_titles(self, title_limit: int) -> bool:
        """判断结构窗口外是否还存在标题候选，避免无意义重复调用 LLM。"""
        if self._document.pagination_kind is not DocumentPaginationKind.STRUCTURAL:
            raise ValueError("structural title count requires structural pagination")
        title_count = sum(
            1
            for page in self._document.pages
            for block in page.blocks
            if block.type is DocumentBlockType.TITLE
        )
        return title_count > title_limit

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
        if not target_bookmark:
            raise ValueError("DOCX index does not contain a target bookmark")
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
        title_evidence = self.build_title_evidence(target.id)
        return ScopeEvidence(
            heading=index_block.text,
            content=title_evidence.content,
            block_ids=(index_block.id, *title_evidence.block_ids),
        )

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
