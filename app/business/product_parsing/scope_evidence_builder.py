from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict

from app.agents.product_scope_output_schemas import EvidenceCandidate
from app.domain.document_ir import DocumentBlock, DocumentBlockType, DocumentIR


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
        candidates: list[EvidenceCandidate] = []
        effective_limit = min(page_limit, self._document.page_count)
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
                        level=block.level,
                    )
                )
        return candidates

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
