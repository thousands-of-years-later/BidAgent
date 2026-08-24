from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.bid_document import BidDocumentType
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceLibraryExtraction,
    BidDeviceLibraryFailureStage,
    BidDeviceLibraryStatus,
    TenderDevice,
    TenderDeviceFact,
)


@dataclass(frozen=True, slots=True)
class TenderDeviceBundle:
    device: TenderDevice
    facts: tuple[TenderDeviceFact, ...]


@runtime_checkable
class BidDeviceLibraryRepository(Protocol):
    async def create_or_get(
        self,
        document_id: UUID,
        document_type: BidDocumentType,
    ) -> BidDeviceLibraryExtraction: ...
    async def get_by_id(self, extraction_id: UUID) -> BidDeviceLibraryExtraction | None: ...
    async def get_by_document_id(self, document_id: UUID) -> BidDeviceLibraryExtraction | None: ...
    async def list_devices(self, extraction_id: UUID, offset: int, limit: int) -> tuple[int, tuple[TenderDevice, ...]]: ...
    async def list_facts(
        self,
        extraction_id: UUID,
        device_id: UUID,
        offset: int,
        limit: int,
    ) -> tuple[int, tuple[TenderDeviceFact, ...]]: ...
    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
        document_type: BidDocumentType,
    ) -> BidDeviceLibraryExtraction | None: ...
    async def save_parse_artifacts(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        artifacts: ParsedDocumentArtifacts,
    ) -> BidDeviceLibraryExtraction: ...
    async def renew_lease(self, extraction_id: UUID, worker_id: str, generation: int, lease_until: datetime) -> bool: ...
    async def finalize(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        *,
        status: BidDeviceLibraryStatus,
        extraction_path: BidDeviceExtractionPath,
        model_name: str,
        vision_model_name: str | None,
        prompt_versions: dict[str, str],
        review_issues: tuple[str, ...],
        devices: tuple[TenderDeviceBundle, ...],
    ) -> BidDeviceLibraryExtraction: ...
    async def require_human_review(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        *,
        extraction_path: BidDeviceExtractionPath,
        model_name: str,
        vision_model_name: str | None,
        prompt_versions: dict[str, str],
        review_issues: tuple[str, ...],
        devices: tuple[TenderDeviceBundle, ...],
    ) -> BidDeviceLibraryExtraction: ...
    async def mark_failed(self, extraction_id: UUID, worker_id: str, generation: int, stage: BidDeviceLibraryFailureStage, error_code: str) -> None: ...
    async def retry_failed(self, extraction_id: UUID) -> BidDeviceLibraryExtraction: ...
