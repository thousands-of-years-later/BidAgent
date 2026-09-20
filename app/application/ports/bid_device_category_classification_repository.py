from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from app.domain.bid_device_category_classification import (
    BidDeviceCategoryAnalysis,
    BidDeviceCategoryClassificationStatus,
    BidDeviceCategoryDecision,
    BidDeviceCategoryFailureStage,
    BidDeviceCategoryHumanReview,
    BidDeviceCategoryMachineRunData,
    BidDeviceCategoryRun,
    BidDeviceCategoryWorkItem,
)


@runtime_checkable
class BidDeviceCategoryClassificationRepository(Protocol):
    """设备类别当前任务、运行历史和人工复核的持久化端口。"""

    async def claim_next(
        self, worker_id: str, lease_until: datetime
    ) -> BidDeviceCategoryWorkItem | None: ...

    async def save_machine_run(
        self,
        work_item: BidDeviceCategoryWorkItem,
        worker_id: str,
        data: BidDeviceCategoryMachineRunData,
    ) -> BidDeviceCategoryAnalysis: ...

    async def mark_failed(
        self,
        work_item: BidDeviceCategoryWorkItem,
        worker_id: str,
        *,
        stage: BidDeviceCategoryFailureStage,
        error_code: str,
    ) -> BidDeviceCategoryAnalysis: ...

    async def renew_lease(
        self,
        analysis_id: UUID,
        worker_id: str,
        generation: int,
        lease_until: datetime,
    ) -> bool: ...

    async def get_by_device_id(
        self, device_id: UUID
    ) -> BidDeviceCategoryAnalysis | None: ...

    async def get_by_document_and_device(
        self, document_id: UUID, device_id: UUID
    ) -> BidDeviceCategoryAnalysis | None: ...

    async def list_by_document(
        self, document_id: UUID, *, offset: int, limit: int
    ) -> tuple[int, tuple[BidDeviceCategoryAnalysis, ...]]: ...

    async def list_by_extraction(
        self, extraction_id: UUID, *, offset: int, limit: int
    ) -> tuple[int, tuple[BidDeviceCategoryAnalysis, ...]]: ...

    async def list_history(
        self, analysis_id: UUID, *, limit: int
    ) -> tuple[
        tuple[BidDeviceCategoryRun, ...],
        tuple[BidDeviceCategoryHumanReview, ...],
    ]: ...

    async def save_human_review(
        self,
        analysis_id: UUID,
        *,
        expected_version: int,
        decision: BidDeviceCategoryDecision,
        category_id: UUID | None,
    ) -> BidDeviceCategoryAnalysis: ...

    async def retry_failed(
        self, analysis_id: UUID
    ) -> BidDeviceCategoryAnalysis: ...
