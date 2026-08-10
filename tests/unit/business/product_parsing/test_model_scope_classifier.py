from __future__ import annotations

from collections import deque

import pytest

from app.agents.product_model_scope_output_schemas import (
    BodyScopeDecision,
    BodyScopeFragment,
    BodyScopeFragmentCategory,
    BodyScopeOutput,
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
    def __init__(self, bodies: list[BodyScopeOutput] | None = None) -> None:
        self._bodies = deque(bodies or [])
        self.body_calls: list[dict[str, object]] = []

    async def classify_body_scope(self, **kwargs: object) -> BodyScopeOutput:
        self.body_calls.append(kwargs)
        return self._bodies.popleft()


def test_concrete_model_matcher_normalizes_width_case_and_avoids_prefix_collision() -> None:
    matcher = ConcreteModelMatcher(("M1", "M10", "ECG 200"))

    assert matcher.find("适用于ｍ１，并支持 ECG200。") == ("M1", "ECG 200")
    assert matcher.find("仅适用于M10") == ("M10",)


def test_concrete_model_matcher_keeps_whitespace_boundary_around_models() -> None:
    """小节号前缀和后续英文单词不应因空白删除而与型号粘连成误边界。"""
    matcher = ConcreteModelMatcher(("iM50", "iM60", "iM70", "iM80"))

    assert matcher.find("10.3 iM50,iM60 SpO2 测量") == ("iM50", "iM60")
    assert matcher.find("iM50,iM60 SpO2 测量") == ("iM50", "iM60")
    assert matcher.find("2.1 iM70") == ("iM70",)
    assert matcher.find("iM501") == ()
    assert matcher.find("iM70A") == ()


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
    analyzer = FakeAnalyzer()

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
    assert analyzer.body_calls == []


@pytest.mark.asyncio
async def test_title_variant_writing_inherits_parent_scope() -> None:
    """标题型号与正文一样由确定性 matcher 提取，变体写法不命中白名单。

    标题写 "ECG1000"（变体），白名单是 "ECG-1000"：确定性匹配匹配不到，
    标题不声明新范围，回退为继承父级（全部）型号。
    """
    document = _document(
        _block("h1", DocumentBlockType.TITLE, "ECG1000 专属功能", level=1),
    )
    analyzer = FakeAnalyzer()

    result = await ModelScopeDocumentTransformer(analyzer).transform(
        document,
        models=("ECG-1000", "ECG-2000"),
    )

    assert result.pages[0].blocks[0].applicable_models == ("ECG-1000", "ECG-2000")


@pytest.mark.asyncio
async def test_child_heading_without_model_inherits_parent_scope() -> None:
    document = _document(
        _block("h1", DocumentBlockType.TITLE, "M1 与 M2", level=1),
        _block("h2", DocumentBlockType.TITLE, "技术参数", level=2),
        _block("text", DocumentBlockType.TEXT, "参数说明"),
    )
    analyzer = FakeAnalyzer()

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
    analyzer = FakeAnalyzer(bodies=bodies)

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


@pytest.mark.asyncio
async def test_body_llm_extracts_variant_model_without_mentioned_hint() -> None:
    """正文含变体写法型号时，LLM 自行提取并映射回白名单原文。

    调用链不再向 LLM 发送 mentioned_models：正文 "ECG-1000" 命中白名单触发
    LLM，LLM 自行识别正文中的 "ECG2000"（变体写法）并返回白名单原样
    "ECG-2000"，程序侧 canonicalize 校验白名单存在性后采用。
    """
    document = _document(
        _block("h1", DocumentBlockType.TITLE, "ECG-1000 与 ECG-2000", level=1),
        _block("t1", DocumentBlockType.TEXT, "ECG-1000 支持自动分析，ECG2000 支持远程传输。"),
    )
    bodies = [
        BodyScopeOutput(
            decision=BodyScopeDecision.COMPLETE,
            fragments=(
                BodyScopeFragment(
                    category=BodyScopeFragmentCategory.MODEL_FACT,
                    content="ECG-1000 支持自动分析。",
                    models=("ECG-1000",),
                ),
                BodyScopeFragment(
                    category=BodyScopeFragmentCategory.MODEL_FACT,
                    content="ECG2000 支持远程传输。",
                    models=("ECG-2000",),
                ),
            ),
            evidence_block_ids=("t1",),
            reason="正文提到两个型号功能",
        ),
    ]
    analyzer = FakeAnalyzer(bodies=bodies)

    result = await ModelScopeDocumentTransformer(analyzer).transform(
        document,
        models=("ECG-1000", "ECG-2000"),
    )

    assert "mentioned_models" not in analyzer.body_calls[0]
    derived = [block for block in result.pages[0].blocks if block.id.startswith("t1-scope-")]
    assert [block.applicable_models for block in derived] == [
        ("ECG-1000",),
        ("ECG-2000",),
    ]
