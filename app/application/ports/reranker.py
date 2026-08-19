from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.domain.product_profile import RerankResult


@runtime_checkable
class Reranker(Protocol):
    """使用完整画像问题对去重后的原文候选重新排序。"""

    @property
    def model_name(self) -> str: ...

    async def rerank(
        self,
        *,
        query: str,
        documents: tuple[str, ...],
        top_n: int,
    ) -> tuple[RerankResult, ...]: ...
