from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.agents.product_profile_output_schemas import ProductProfileExtractionOutput
from app.domain.product_profile import ProductProfileAspect, ProductSemanticCandidate


@runtime_checkable
class ProductProfileExtractor(Protocol):
    """仅依据 rerank top5 白名单证据提取单个画像方面。"""

    @property
    def model_name(self) -> str: ...

    async def extract(
        self,
        *,
        product_name: str,
        product_model: str | None,
        aspect: ProductProfileAspect,
        query: str,
        candidates: tuple[ProductSemanticCandidate, ...],
    ) -> ProductProfileExtractionOutput: ...
