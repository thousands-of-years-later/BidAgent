from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.agents.product_model_scope_output_schemas import (
    BodyScopeInputBlock,
    BodyScopeOutput,
    HeadingScopeOutput,
)


@runtime_checkable
class ProductModelScopeAnalyzer(Protocol):
    """逐标题和逐正文鉴别适用型号所需的受约束 LLM 操作。"""

    async def judge_heading_scope(
        self,
        *,
        block_id: str,
        title: str,
        inherited_models: tuple[str, ...],
        all_models: tuple[str, ...],
    ) -> HeadingScopeOutput: ...

    async def classify_body_scope(
        self,
        *,
        heading: str | None,
        inherited_models: tuple[str, ...],
        mentioned_models: tuple[str, ...],
        all_models: tuple[str, ...],
        blocks: tuple[BodyScopeInputBlock, ...],
        allow_need_more: bool,
    ) -> BodyScopeOutput: ...
