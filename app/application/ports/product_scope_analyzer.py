from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.agents.product_scope_output_schemas import (
    CandidateSelectionOutput,
    EvidenceCandidate,
    ProductExtractionOutput,
)


@runtime_checkable
class ProductScopeAnalyzer(Protocol):
    """产品数量判断所需的三个受约束 LLM 操作。"""

    async def judge_document_title(self, document_title: str) -> ProductExtractionOutput: ...

    async def select_evidence_candidates(
        self, candidates: list[EvidenceCandidate]
    ) -> CandidateSelectionOutput: ...

    async def extract_product_identities(
        self,
        *,
        heading: str,
        content: str,
        block_ids: tuple[str, ...],
    ) -> ProductExtractionOutput: ...
