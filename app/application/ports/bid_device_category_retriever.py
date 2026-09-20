from __future__ import annotations

from typing import Mapping, Protocol, runtime_checkable

from app.domain.bid_device_category_classification import (
    BidDeviceCategoryAspectSimilarity,
    BidDeviceCategoryVectorReference,
)
from app.domain.category_profile import CategorySemanticAspect


@runtime_checkable
class BidDeviceCategoryRetriever(Protocol):
    """在类别当前向量白名单内执行设备稀疏语义的同类型 kNN。"""

    async def retrieve_bid_device_category_similarities(
        self,
        *,
        query_vectors: Mapping[CategorySemanticAspect, tuple[float, ...]],
        expected_vectors: tuple[BidDeviceCategoryVectorReference, ...],
    ) -> tuple[BidDeviceCategoryAspectSimilarity, ...]: ...
