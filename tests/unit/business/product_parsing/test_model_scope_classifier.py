from __future__ import annotations

from collections import deque

import pytest

from app.agents.product_model_scope_output_schemas import (
    BodyScopeDecision,
    BodyScopeFragment,
    BodyScopeFragmentCategory,
    BodyScopeOutput,
    HeadingScopeDecision,
    HeadingScopeOutput,
)
from app.business.product_parsing.model_scope_classifier import (
    ConcreteModelMatcher,
    ModelScopeDocumentTransformer,
)
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
)


def _block(
    block_id: str,
    block_type: DocumentBlockType,
    text: str,
    *,
    level: int | None = None,
) -> DocumentBlock:
    return DocumentBlock(
        id=block_id,
        type=block_type,
        text=text,
        level=level,
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer=f"/{block_id}",
            mineru_page_idx=0,
        ),
    )


def _document(*blocks: DocumentBlock) -> DocumentIR:
    return DocumentIR(
        schema_version="2.0",
        document_id="document-1",
        parser_name="MinerU",
        parser_version="3.4.4",
        parser_backend="pipeline",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=blocks,
            ),
        ),
    )


class FakeAnalyzer:
    def __init__(
        self,
        *,
        headings: dict[str, HeadingScopeOutput],
        bodies: list[BodyScopeOutput] | None = None,
    ) -> None:
        self._headings = headings
        self._bodies = deque(bodies or [])
        self.heading_calls: list[dict[str, object]] = []
        self.body_calls: list[dict[str, object]] = []

    async def judge_heading_scope(self, **kwargs: object) -> HeadingScopeOutput:
        self.heading_calls.append(kwargs)
        return self._headings[str(kwargs["block_id"])]

    async def classify_body_scope(self, **kwargs: object) -> BodyScopeOutput:
        self.body_calls.append(kwargs)
        return self._bodies.popleft()


def _heading(
    block_id: str,
    decision: HeadingScopeDecision,
    *models: str,
) -> HeadingScopeOutput:
    return HeadingScopeOutput(
        decision=decision,
        models=models,
        evidence_block_id=block_id,
        reason="测试",
    )


def test_concrete_model_matcher_normalizes_width_case_and_avoids_prefix_collision() -> None:
    matcher = ConcreteModelMatcher(("M1", "M10", "ECG 200"))

    assert matcher.find("适用于ｍ１，并支持 ECG200。") == ("M1", "ECG 200")
    assert matcher.find("仅适用于M10") == ("M10",)


@pytest.mark.asyncio
async def test_transformer_applies_heading_table_and_non_text_rules() -> None:
    document = _document(
        _block("index", DocumentBlockType.INDEX, "目录"),
        _block("intro", DocumentBlockType.TEXT, "通用安全说明"),
        _block("h1", DocumentBlockType.TITLE, "M1、M2 通用功能", level=1),
        _block("general", DocumentBlockType.TEXT, "具备自动分析功能"),
        _block("h2", DocumentBlockType.TITLE, "M2 专属功能", level=2),
        _block("table", DocumentBlockType.TABLE, "型号 | 参数\nM1 | 10"),
        _block("equation", DocumentBlockType.EQUATION, "x = 1"),
        _block("image", DocumentBlockType.IMAGE, "figure.png"),
        _block("page", DocumentBlockType.PAGE_NUMBER, "1"),
        _block("other", DocumentBlockType.OTHER, "附注"),
    )
    analyzer = FakeAnalyzer(
        headings={
            "h1": _heading("h1", HeadingScopeDecision.EXPLICIT, "M1", "M2"),
            "h2": _heading("h2", HeadingScopeDecision.EXPLICIT, "M2"),
        }
    )

    result = await ModelScopeDocumentTransformer(analyzer).transform(
        document,
        models=("M1", "M2"),
    )

    blocks = {block.id: block for block in result.pages[0].blocks}
    assert set(blocks) == {"intro", "h1", "general", "h2", "table", "equation", "other"}
    assert blocks["intro"].applicable_models == ("M1", "M2")
    assert blocks["general"].applicable_models == ("M1", "M2")
    assert blocks["h2"].applicable_models == ("M2",)
    assert blocks["table"].applicable_models == ("M1",)
    assert blocks["equation"].applicable_models == ("M2",)
    assert blocks["other"].applicable_models == ("M2",)
    assert [call["block_id"] for call in analyzer.heading_calls] == ["h1", "h2"]
    assert analyzer.body_calls == []


@pytest.mark.asyncio
async def test_child_heading_without_model_inherits_parent_scope() -> None:
    document = _document(
        _block("h1", DocumentBlockType.TITLE, "M1 与 M2", level=1),
        _block("h2", DocumentBlockType.TITLE, "技术参数", level=2),
        _block("text", DocumentBlockType.TEXT, "参数说明"),
    )
    analyzer = FakeAnalyzer(
        headings={
            "h1": _heading("h1", HeadingScopeDecision.EXPLICIT, "M1", "M2"),
            "h2": _heading("h2", HeadingScopeDecision.INHERIT),
        }
    )

    result = await ModelScopeDocumentTransformer(analyzer).transform(
        document,
        models=("M1", "M2"),
    )

    assert result.pages[0].blocks[-1].applicable_models == ("M1", "M2")


@pytest.mark.asyncio
async def test_body_lookahead_adds_three_text_blocks_and_stops_at_next_heading() -> None:
    document = _document(
        _block("h1", DocumentBlockType.TITLE, "M1 与 M2", level=1),
        _block("t1", DocumentBlockType.TEXT, "M1具有以下功能："),
        _block("t2", DocumentBlockType.TEXT, "功能一"),
        _block("table", DocumentBlockType.TABLE, "参数 | 数值"),
        _block("t3", DocumentBlockType.LIST, "功能二"),
        _block("t4", DocumentBlockType.TEXT, "功能三"),
        _block("t5", DocumentBlockType.TEXT, "功能四"),
        _block("t6", DocumentBlockType.TEXT, "功能五"),
        _block("h2", DocumentBlockType.TITLE, "后续章节", level=1),
        _block("after", DocumentBlockType.TEXT, "不得作为上文下文"),
    )
    bodies = [
        BodyScopeOutput(
            decision=BodyScopeDecision.NEED_MORE,
            fragments=(),
            evidence_block_ids=("t1",),
            reason="需要下文",
        ),
        BodyScopeOutput(
            decision=BodyScopeDecision.NEED_MORE,
            fragments=(),
            evidence_block_ids=("t1", "t2", "t3", "t4"),
            reason="需要下文",
        ),
        BodyScopeOutput(
            decision=BodyScopeDecision.COMPLETE,
            fragments=(
                BodyScopeFragment(
                    category=BodyScopeFragmentCategory.INHERITED,
                    content="以下为功能说明。",
                    models=(),
                ),
                BodyScopeFragment(
                    category=BodyScopeFragmentCategory.MODEL_FACT,
                    content="M1具有功能一至功能五。",
                    models=("M1",),
                ),
            ),
            evidence_block_ids=("t1", "t2", "t3", "t4", "t5", "t6"),
            reason="信息完整",
        ),
    ]
    analyzer = FakeAnalyzer(
        headings={
            "h1": _heading("h1", HeadingScopeDecision.EXPLICIT, "M1", "M2"),
            "h2": _heading("h2", HeadingScopeDecision.INHERIT),
        },
        bodies=bodies,
    )

    result = await ModelScopeDocumentTransformer(analyzer).transform(
        document,
        models=("M1", "M2"),
    )

    assert [len(call["blocks"]) for call in analyzer.body_calls] == [1, 4, 6]
    assert [call["allow_need_more"] for call in analyzer.body_calls] == [True, True, False]
    assert all(
        input_block.block_id != "after"
        for call in analyzer.body_calls
        for input_block in call["blocks"]
    )
    output_blocks = result.pages[0].blocks
    derived = [block for block in output_blocks if block.id.startswith("t1-scope-")]
    assert [block.applicable_models for block in derived] == [("M1", "M2"), ("M1",)]
    assert derived[0].source_block_ids == ("t1", "t2", "t3", "t4", "t5", "t6")
    assert not any(block.id in {"t2", "t3", "t4", "t5", "t6"} for block in output_blocks)
    assert any(block.id == "table" for block in output_blocks)
