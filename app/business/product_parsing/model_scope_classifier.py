from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.agents.product_model_scope_output_schemas import (
    BodyScopeDecision,
    BodyScopeFragmentCategory,
    BodyScopeInputBlock,
    BodyScopeOutput,
)
from app.application.ports.product_model_scope_analyzer import (
    ProductModelScopeAnalyzer,
)
from app.domain.document_ir import DocumentBlock, DocumentBlockType, DocumentIR
from app.domain.product_model_scope import (
    MODEL_SCOPE_SCHEMA_VERSION,
    ScopedBlockSourceReference,
    ScopedDocumentBlock,
    ScopedDocumentIR,
    ScopedDocumentPage,
    normalized_model_key,
)


BODY_LOOKAHEAD_BLOCK_COUNT = 3
DEFAULT_HEADING_LEVEL = 1
DERIVED_SCOPE_ID_TEMPLATE = "{block_id}-scope-{position:02d}"


class ConcreteModelMatcher:
    """只在首阶段白名单内做确定性具体型号文本匹配。"""

    def __init__(self, models: tuple[str, ...]) -> None:
        if len(models) < 2:
            raise ValueError("model scope matching requires at least two models")
        self._models = tuple(model.strip() for model in models)
        self._keys = tuple(normalized_model_key(model) for model in self._models)
        if any(not key for key in self._keys) or len(set(self._keys)) != len(self._keys):
            raise ValueError("model whitelist must contain distinct concrete models")
        self._patterns = tuple(self._build_pattern(key) for key in self._keys)

    @property
    def models(self) -> tuple[str, ...]:
        return self._models

    def find(self, text: str) -> tuple[str, ...]:
        """按白名单顺序返回出现的型号，并阻止字母数字前缀误匹配。

        在保留空白的文本上匹配，空白本身就是合法边界；型号键内部空白
        允许省略（如文本 ECG200 可命中白名单 ECG 200）。前后不允许与
        字母数字粘连，防止 iM501 误匹配 iM50。
        """
        normalized_text = unicodedata.normalize("NFKC", text).casefold()
        matches: list[str] = []
        for model, pattern in zip(self._models, self._patterns, strict=True):
            if pattern.search(normalized_text):
                matches.append(model)
        return tuple(matches)

    @staticmethod
    def _build_pattern(key: str) -> re.Pattern[str]:
        """型号键转正则：内部空白段可省略，前后用零宽断言阻止字母数字粘连。"""
        inner = r"\s*".join(re.escape(part) for part in key.split())
        return re.compile(rf"(?<![a-z0-9]){inner}(?![a-z0-9])")

    def canonicalize(self, models: tuple[str, ...]) -> tuple[str, ...]:
        """把 LLM 展示差异映射回白名单文本，并拒绝白名单外型号。"""
        requested = {normalized_model_key(model) for model in models}
        allowed = set(self._keys)
        if not requested.issubset(allowed):
            raise ValueError("LLM returned a model outside the document whitelist")
        return tuple(
            model for model, key in zip(self._models, self._keys, strict=True) if key in requested
        )


@dataclass(frozen=True, slots=True)
class HeadingScopeFrame:
    """标题栈中的有效范围及标题文本。"""

    level: int
    models: tuple[str, ...]
    title: str


class HeadingScopeStack:
    """按标题级别维护最近有效的具体型号范围。"""

    def __init__(self, all_models: tuple[str, ...]) -> None:
        self._all_models = all_models
        self._frames: list[HeadingScopeFrame] = []

    @property
    def current_models(self) -> tuple[str, ...]:
        return self._frames[-1].models if self._frames else self._all_models

    @property
    def current_title(self) -> str | None:
        return self._frames[-1].title if self._frames else None

    def parent_models(self, level: int | None) -> tuple[str, ...]:
        effective_level = level or DEFAULT_HEADING_LEVEL
        while self._frames and self._frames[-1].level >= effective_level:
            self._frames.pop()
        return self.current_models

    def push(
        self,
        *,
        level: int | None,
        models: tuple[str, ...],
        title: str,
    ) -> None:
        self._frames.append(
            HeadingScopeFrame(
                level=level or DEFAULT_HEADING_LEVEL,
                models=models,
                title=title,
            )
        )


@dataclass(frozen=True, slots=True)
class PositionedBlock:
    page_index: int
    position: int
    block: DocumentBlock


class ModelScopeDocumentTransformer:
    """按确定性结构规则编排正文 LLM，并生成逐块型号范围派生文档。

    标题型号用与正文相同的确定性匹配提取（matcher.find），不再调用 LLM；
    正文型号事实仍由 LLM 拆分鉴别。
    """

    def __init__(self, analyzer: ProductModelScopeAnalyzer) -> None:
        self._analyzer = analyzer

    async def transform(
        self,
        document: DocumentIR,
        *,
        models: tuple[str, ...],
    ) -> ScopedDocumentIR:
        matcher = ConcreteModelMatcher(models)
        scope_stack = HeadingScopeStack(matcher.models)
        flattened = self._flatten(document)
        output_by_page: list[list[ScopedDocumentBlock]] = [
            [] for _ in document.pages
        ]
        consumed_positions: set[int] = set()

        for positioned in flattened:
            if positioned.position in consumed_positions:
                continue
            block = positioned.block
            if block.type in {
                DocumentBlockType.INDEX,
                DocumentBlockType.IMAGE,
                DocumentBlockType.PAGE_NUMBER,
            }:
                continue
            if block.type is DocumentBlockType.TITLE:
                scoped = self._transform_title(block, matcher, scope_stack)
                output_by_page[positioned.page_index].append(scoped)
                continue
            if block.type in {DocumentBlockType.TEXT, DocumentBlockType.LIST}:
                mentioned = matcher.find(block.text)
                if not mentioned:
                    output_by_page[positioned.page_index].append(
                        self._copy_block(block, scope_stack.current_models)
                    )
                    continue
                derived, consumed = await self._transform_body(
                    flattened=flattened,
                    trigger=positioned,
                    matcher=matcher,
                    scope_stack=scope_stack,
                )
                output_by_page[positioned.page_index].extend(derived)
                consumed_positions.update(consumed)
                continue
            applicable_models = (
                matcher.find(block.text)
                if block.type is DocumentBlockType.TABLE
                else ()
            )
            output_by_page[positioned.page_index].append(
                self._copy_block(
                    block,
                    applicable_models or scope_stack.current_models,
                )
            )

        pages = tuple(
            ScopedDocumentPage(
                document_order=page.document_order,
                physical_page_number=page.physical_page_number,
                printed_page_label=page.printed_page_label,
                blocks=tuple(output_by_page[page_index]),
            )
            for page_index, page in enumerate(document.pages)
        )
        return ScopedDocumentIR(
            schema_version=MODEL_SCOPE_SCHEMA_VERSION,
            source_document_ir_schema_version=document.schema_version,
            document_id=document.document_id,
            parser_name=document.parser_name,
            parser_version=document.parser_version,
            parser_backend=document.parser_backend,
            pagination_kind=document.pagination_kind,
            models=matcher.models,
            pages=pages,
        )

    def _transform_title(
        self,
        block: DocumentBlock,
        matcher: ConcreteModelMatcher,
        scope_stack: HeadingScopeStack,
    ) -> ScopedDocumentBlock:
        """用与正文具体型号相同的确定性方法提取标题中的型号。

        标题文本按白名单确定性匹配出哪些具体型号就声明哪些范围；一个都
        没匹配到时继承父级范围。不再依赖 LLM 语义判断。
        """
        inherited_models = scope_stack.parent_models(block.level)
        mentioned = matcher.find(block.text)
        effective_models = mentioned or inherited_models
        scope_stack.push(
            level=block.level,
            models=effective_models,
            title=block.text,
        )
        return self._copy_block(block, effective_models)

    async def _transform_body(
        self,
        *,
        flattened: tuple[PositionedBlock, ...],
        trigger: PositionedBlock,
        matcher: ConcreteModelMatcher,
        scope_stack: HeadingScopeStack,
    ) -> tuple[tuple[ScopedDocumentBlock, ...], set[int]]:
        accumulated = [trigger]
        search_position = trigger.position
        while True:
            lookahead = self._next_body_blocks(
                flattened,
                after_position=search_position,
                limit=BODY_LOOKAHEAD_BLOCK_COUNT,
            )
            allow_need_more = bool(lookahead)
            input_blocks = tuple(
                BodyScopeInputBlock(
                    block_id=item.block.id,
                    block_type=item.block.type,
                    text=item.block.text,
                )
                for item in accumulated
            )
            output = await self._analyzer.classify_body_scope(
                heading=scope_stack.current_title,
                inherited_models=scope_stack.current_models,
                all_models=matcher.models,
                blocks=input_blocks,
                allow_need_more=allow_need_more,
            )
            self._validate_body_evidence(output, input_blocks)
            if output.decision is BodyScopeDecision.COMPLETE:
                return (
                    self._body_output_blocks(
                        output=output,
                        source_blocks=accumulated,
                        trigger=trigger.block,
                        matcher=matcher,
                        inherited_models=scope_stack.current_models,
                    ),
                    {item.position for item in accumulated},
                )
            if not allow_need_more:
                raise ValueError("LLM requested more body context after section end")
            accumulated.extend(lookahead)
            search_position = lookahead[-1].position

    @staticmethod
    def _next_body_blocks(
        flattened: tuple[PositionedBlock, ...],
        *,
        after_position: int,
        limit: int,
    ) -> list[PositionedBlock]:
        results: list[PositionedBlock] = []
        for item in flattened[after_position + 1 :]:
            if item.block.type is DocumentBlockType.TITLE:
                break
            if item.block.type in {DocumentBlockType.TEXT, DocumentBlockType.LIST}:
                results.append(item)
                if len(results) == limit:
                    break
        return results

    @staticmethod
    def _validate_body_evidence(
        output: BodyScopeOutput,
        blocks: tuple[BodyScopeInputBlock, ...],
    ) -> None:
        expected = tuple(block.block_id for block in blocks)
        if output.evidence_block_ids != expected:
            raise ValueError("LLM returned invalid body evidence block ids")

    @staticmethod
    def _body_output_blocks(
        *,
        output: BodyScopeOutput,
        source_blocks: list[PositionedBlock],
        trigger: DocumentBlock,
        matcher: ConcreteModelMatcher,
        inherited_models: tuple[str, ...],
    ) -> tuple[ScopedDocumentBlock, ...]:
        source_references = tuple(
            ScopedBlockSourceReference(
                block_id=item.block.id,
                source=item.block.source,
            )
            for item in source_blocks
        )
        derived: list[ScopedDocumentBlock] = []
        for position, fragment in enumerate(output.fragments, start=1):
            if fragment.category is BodyScopeFragmentCategory.INHERITED:
                applicable_models = inherited_models
            else:
                # canonicalize 验证 LLM 输出的型号存在于白名单并映射回白名单
                # 原文；白名单外输出由适配器校验并触发有限重试。
                applicable_models = matcher.canonicalize(fragment.models)
            derived.append(
                ScopedDocumentBlock(
                    id=DERIVED_SCOPE_ID_TEMPLATE.format(
                        block_id=trigger.id,
                        position=position,
                    ),
                    type=trigger.type,
                    text=fragment.content,
                    bbox=trigger.bbox,
                    applicable_models=applicable_models,
                    source_blocks=source_references,
                )
            )
        return tuple(derived)

    @staticmethod
    def _copy_block(
        block: DocumentBlock,
        applicable_models: tuple[str, ...],
    ) -> ScopedDocumentBlock:
        return ScopedDocumentBlock(
            id=block.id,
            type=block.type,
            text=block.text,
            level=block.level,
            bbox=block.bbox,
            target_bookmark=block.target_bookmark,
            applicable_models=applicable_models,
            source_blocks=(
                ScopedBlockSourceReference(block_id=block.id, source=block.source),
            ),
        )

    @staticmethod
    def _flatten(document: DocumentIR) -> tuple[PositionedBlock, ...]:
        flattened: list[PositionedBlock] = []
        position = 0
        for page_index, page in enumerate(document.pages):
            for block in page.blocks:
                flattened.append(
                    PositionedBlock(
                        page_index=page_index,
                        position=position,
                        block=block,
                    )
                )
                position += 1
        return tuple(flattened)
