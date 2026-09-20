from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.agents.bid_device_category_classification_output_schemas import (
    BidDeviceCategoryAgentOutput,
)
from app.domain.bid_device_category_classification import (
    BidDeviceCategoryCandidate,
    BidDeviceCategoryScoringDecision,
    BidDeviceSemanticFeature,
)


@runtime_checkable
class BidDeviceCategoryAgent(Protocol):
    @property
    def model_name(self) -> str: ...

    async def disambiguate(
        self,
        *,
        device_name: str,
        semantic_features: tuple[BidDeviceSemanticFeature, ...],
        category_a: BidDeviceCategoryCandidate,
        category_b: BidDeviceCategoryCandidate,
        scoring: BidDeviceCategoryScoringDecision,
    ) -> BidDeviceCategoryAgentOutput: ...

