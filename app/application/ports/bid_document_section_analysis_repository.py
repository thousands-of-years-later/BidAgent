from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.bid_document_section import (
    BidDocumentSectionAnalysis,
    BidDocumentSectionAnalysisStatus,
    BidDocumentSectionFailureStage,
    TenderTopLevelSection,
)


@runtime_checkable
class BidDocumentSectionAnalysisRepository(Protocol):
    """招标文件章节异步任务的持久化端口。"""

    async def create_or_get(self, document_id: UUID) -> BidDocumentSectionAnalysis: ...

    async def get_by_id(
        self,
        analysis_id: UUID,
    ) -> BidDocumentSectionAnalysis | None: ...

    async def get_by_document_id(
        self,
        document_id: UUID,
    ) -> BidDocumentSectionAnalysis | None: ...

    async def set_status(
        self,
        analysis_id: UUID,
        status: BidDocumentSectionAnalysisStatus,
    ) -> BidDocumentSectionAnalysis: ...

    async def save_parse_artifacts(
        self,
        analysis_id: UUID,
        artifacts: ParsedDocumentArtifacts,
    ) -> BidDocumentSectionAnalysis: ...

    async def save_candidates(
        self,
        analysis_id: UUID,
        candidates: tuple[TenderTopLevelSection, ...],
    ) -> BidDocumentSectionAnalysis: ...

    async def complete(
        self,
        analysis_id: UUID,
        section_identifier: str,
        *,
        model_name: str,
        prompt_version: str,
    ) -> BidDocumentSectionAnalysis: ...

    async def require_human_review(
        self,
        analysis_id: UUID,
    ) -> BidDocumentSectionAnalysis: ...

    async def retry_failed(
        self,
        analysis_id: UUID,
    ) -> BidDocumentSectionAnalysis: ...

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> BidDocumentSectionAnalysis | None: ...

    async def renew_lease(
        self,
        analysis_id: UUID,
        worker_id: str,
        lease_until: datetime,
    ) -> bool: ...

    async def mark_failed(
        self,
        analysis_id: UUID,
        stage: BidDocumentSectionFailureStage,
        error_code: str,
    ) -> None: ...

