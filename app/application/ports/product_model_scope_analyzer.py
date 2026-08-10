from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.agents.product_model_scope_output_schemas import (
    BodyScopeInputBlock,
    BodyScopeOutput,
)


@runtime_checkable
class ProductModelScopeAnalyzer(Protocol):
    """逐正文鉴别适用型号所需的受约束 LLM 操作。

    标题型号由确定性匹配提取，不经过 LLM。
    """

    async def classify_body_scope(
        self,
        *,
        heading: str | None,
        inherited_models: tuple[str, ...],
        all_models: tuple[str, ...],
        blocks: tuple[BodyScopeInputBlock, ...],
        allow_need_more: bool,
    ) -> BodyScopeOutput: ...
