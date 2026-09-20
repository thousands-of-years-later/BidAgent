from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.agents.bid_device_category_classification_output_schemas import (
    BidDeviceSemanticFeatureMappingOutput,
)
from app.domain.bid_device_library import TenderDeviceFact


@runtime_checkable
class BidDeviceSemanticFeatureMapper(Protocol):
    @property
    def model_name(self) -> str: ...

    async def map_features(
        self,
        *,
        device_name: str,
        facts: tuple[TenderDeviceFact, ...],
    ) -> BidDeviceSemanticFeatureMappingOutput: ...

