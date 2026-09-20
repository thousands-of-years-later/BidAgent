from __future__ import annotations

from uuid import UUID

from app.application.ports.bid_device_product_compliance_repository import (
    BidDeviceProductComplianceRepository,
)
from app.domain.bid_device_product_compliance import ComplianceDecision


class StartBidDeviceProductComplianceHandler:
    """显式、幂等地启动一台已归类设备对同类别产品的匹配。"""

    def __init__(self, repository: BidDeviceProductComplianceRepository) -> None:
        self._repository = repository

    async def handle(self, document_id: UUID, device_id: UUID):
        return await self._repository.start(document_id, device_id)


class GetBidDeviceProductComplianceHandler:
    def __init__(self, repository: BidDeviceProductComplianceRepository) -> None:
        self._repository = repository

    async def handle(self, document_id: UUID, device_id: UUID):
        return await self._repository.get(document_id, device_id)


class GetBidDeviceProductComplianceProductHandler:
    def __init__(self, repository: BidDeviceProductComplianceRepository) -> None:
        self._repository = repository

    async def handle(self, document_id: UUID, device_id: UUID, product_id: UUID):
        return await self._repository.get_product(document_id, device_id, product_id)


class GetBidDeviceProductComplianceHistoryHandler:
    def __init__(self, repository: BidDeviceProductComplianceRepository) -> None:
        self._repository = repository

    async def handle(
        self,
        document_id: UUID,
        device_id: UUID,
        product_id: UUID,
        fact_id: UUID,
    ):
        return await self._repository.list_requirement_history(
            document_id,
            device_id,
            product_id,
            fact_id,
        )


class ReviewBidDeviceProductComplianceHandler:
    def __init__(self, repository: BidDeviceProductComplianceRepository) -> None:
        self._repository = repository

    async def handle(
        self,
        document_id: UUID,
        device_id: UUID,
        product_id: UUID,
        fact_id: UUID,
        *,
        expected_task_version: int,
        decision: ComplianceDecision,
        reason_code: str,
        product_source_ids: tuple[UUID, ...],
        product_quote: str | None,
    ):
        return await self._repository.save_human_review(
            document_id,
            device_id,
            product_id,
            fact_id,
            expected_task_version=expected_task_version,
            decision=decision,
            reason_code=reason_code,
            product_source_ids=product_source_ids,
            product_quote=product_quote,
        )


class RetryBidDeviceProductComplianceHandler:
    def __init__(self, repository: BidDeviceProductComplianceRepository) -> None:
        self._repository = repository

    async def handle(self, document_id: UUID, device_id: UUID):
        return await self._repository.retry_failed(document_id, device_id)
