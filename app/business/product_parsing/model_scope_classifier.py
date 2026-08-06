from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.agents.product_model_scope_output_schemas import (
    BodyScopeDecision,
    BodyScopeFragmentCategory,
    BodyScopeInputBlock,
    BodyScopeOutput,
    HeadingScopeDecision,
    HeadingScopeOutput,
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
MATCH_WHITESPACE_PATTERN = re.compile(r"\s+")


class ConcreteModelMatcher:
    """只在首阶段白名单内做确定性具体型号文本匹配。"""

    def __init__(self, models: tuple[str, ...]) -> None:
        if len(models) < 2:
            raise ValueError("model scope matching requires at least two models")
        self._models = tuple(model.strip() for model in models)
        self._keys = tuple(normalized_model_key(model) for model in self._models)
        if any(not key for key in self._keys) or len(set(self._keys)) != len(self._keys):
            raise ValueError("model whitelist must contain distinct concrete models")

    @property
    def models(self) -> tuple[str, ...]:
        return self._models

    def find(self, text: str) -> tuple[str, ...]:
        """按白名单顺序返回出现的型号，并阻止字母数字前缀误匹配。"""
        normalized_text = MATCH_WHITESPACE_PATTERN.sub(
            "",
            unicodedata.normalize("NFKC", text),
        ).casefold()
        matches: list[str] = []
        for model, key in zip(self._models, self._keys, strict=True):
            if self._contains_with_boundary(normalized_text, key):
                matches.append(model)
        return tuple(matches)

    def canonicalize(self, models: tuple[str, ...]) -> tuple[str, ...]:
        """把 LLM 展示差异映射回白名单文本，并拒绝白名单外型号。"""
        requested = {normalized_model_key(model) for model in models}
        allowed = set(self._keys)
        if not requested.issubset(allowed):
            raise ValueError("LLM returned a model outside the document whitelist")
        return tuple(
            model for model, key in zip(self._models, self._keys, strict=True) if key in requested
        )

    @staticmethod
    def _contains_with_boundary(text: str, model: str) -> bool:
        start = 0
        while True:
            position = text.find(model, start)
            if position < 0:
                return False
            end = position + len(model)
            before = text[position - 1] if position > 0 else ""
            after = text[end] if end < len(text) else ""
            before_conflicts = (
                bool(before) and before.isascii() and before.isalnum()
            )
            after_conflicts = bool(after) and after.isascii() and after.isalnum()
            if not before_conflicts and not after_conflicts:
                return True
            start = position + 1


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
    """按确定性结构规则编排 LLM，并生成逐块型号范围派生文档。"""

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
                scoped = await self._transform_title(block, matcher, scope_stack)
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

    async def _transform_title(
        self,
        block: DocumentBlock,
        matcher: ConcreteModelMatcher,
        scope_stack: HeadingScopeStack,
    ) -> ScopedDocumentBlock:
        inherited_models = scope_stack.parent_models(block.level)
        mentioned_models = matcher.find(block.text)
        output = await self._analyzer.judge_heading_scope(
            block_id=block.id,
            title=block.text,
            inherited_models=inherited_models,
            all_models=matcher.models,
        )
        self._validate_heading_output(output, block.id, mentioned_models, matcher)
        effective_models = (
            matcher.canonicalize(output.models)
            if output.decision is HeadingScopeDecision.EXPLICIT
            else inherited_models
        )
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
            mentioned_models = matcher.find(
                "\n".join(item.block.text for item in accumulated)
            )
            output = await self._analyzer.classify_body_scope(
                heading=scope_stack.current_title,
                inherited_models=scope_stack.current_models,
                mentioned_models=mentioned_models,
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
                        mentioned_models=mentioned_models,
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
    def _validate_heading_output(
        output: HeadingScopeOutput,
        block_id: str,
        mentioned_models: tuple[str, ...],
        matcher: ConcreteModelMatcher,
    ) -> None:
        if output.evidence_block_id != block_id:
            raise ValueError("LLM returned an invalid heading evidence block")
        returned = matcher.canonicalize(output.models)
        if output.decision is HeadingScopeDecision.EXPLICIT:
            if set(returned) != set(mentioned_models):
                raise ValueError("explicit heading models must equal models in title")
        elif mentioned_models:
            raise ValueError("heading containing concrete models must be explicit")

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
        mentioned_models: tuple[str, ...],
    ) -> tuple[ScopedDocumentBlock, ...]:
        source_references = tuple(
            ScopedBlockSourceReference(
                block_id=item.block.id,
                source=item.block.source,
            )
            for item in source_blocks
        )
        mentioned_keys = {normalized_model_key(model) for model in mentioned_models}
        derived: list[ScopedDocumentBlock] = []
        for position, fragment in enumerate(output.fragments, start=1):
            if fragment.category is BodyScopeFragmentCategory.INHERITED:
                applicable_models = inherited_models
            else:
                applicable_models = matcher.canonicalize(fragment.models)
                if not {
                    normalized_model_key(model) for model in applicable_models
                }.issubset(mentioned_keys):
                    raise ValueError("body fact model was not mentioned in supplied text")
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
