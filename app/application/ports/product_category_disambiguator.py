from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.agents.product_category_classification_output_schemas import (
    ProductCategoryDisambiguationOutput,
)
from app.domain.product_profile import ProductSemanticCandidate


@runtime_checkable
class ProductCategoryDisambiguator(Protocol):
    """使用易混边界和白名单 Product 原文在两个类别中作严格选择。"""

    @property
    def model_name(self) -> str: ...

    async def disambiguate(
        self,
        *,
        product_name: str,
        product_model: str | None,
        category_a_name: str,
        category_a_features: tuple[str, ...],
        category_b_name: str,
        category_b_features: tuple[str, ...],
        candidates: tuple[ProductSemanticCandidate, ...],
    ) -> ProductCategoryDisambiguationOutput: ...
