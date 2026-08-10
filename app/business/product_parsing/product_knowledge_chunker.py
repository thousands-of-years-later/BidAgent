from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from uuid import UUID

from app.application.ports.text_token_counter import TextTokenCounter
from app.business.product_parsing.product_specification_extractor import (
    ProductSpecificationExtractor,
)
from app.domain.document_ir import DocumentBlockType
from app.domain.product import (
    ProductKnowledgeData,
    ProductSemanticTextData,
    ProductSourceReference,
    ProductSpecificationData,
)
from app.domain.product_model_scope import (
    ScopedDocumentBlock,
    ScopedDocumentIR,
    normalized_model_key,
)
from app.shared.constants import (
    PRODUCT_CHUNK_BODY_LABEL,
    PRODUCT_CHUNK_DEFAULT_HEADING_LEVEL,
    PRODUCT_CHUNK_HEADING_LABEL,
    PRODUCT_CHUNK_HEADING_SEPARATOR,
    PRODUCT_CHUNK_MAX_TOKENS,
    PRODUCT_CHUNK_MIN_TOKENS,
    PRODUCT_CHUNK_SECTION_SEPARATOR,
)


VISIBLE_BODY_TYPES = frozenset(
    {
        DocumentBlockType.TEXT,
        DocumentBlockType.LIST,
        DocumentBlockType.TABLE,
        DocumentBlockType.EQUATION,
        DocumentBlockType.OTHER,
    }
)
CHINESE_SENTENCE_END_PATTERN = re.compile(r"[。！？；!?;][”’」』）》】\"']*")
ENGLISH_PERIOD_END_PATTERN = re.compile(r"(?<!\d)\.[”’」』）》】\"']*(?=\s|$)")
LINE_BREAK_PATTERN = re.compile(r"\r?\n+")


@dataclass(frozen=True, slots=True)
class HeadingFrame:
    level: int
    text: str
    source_refs: tuple[ProductSourceReference, ...]


@dataclass(frozen=True, slots=True)
class SectionUnit:
    heading_path: tuple[str, ...]
    body: str
    source_refs: tuple[ProductSourceReference, ...]


class ProductKnowledgeChunker:
    """按标题结构、型号适用范围和 token 规则生成产品知识。"""

    def __init__(
        self,
        token_counter: TextTokenCounter,
        *,
        min_tokens: int = PRODUCT_CHUNK_MIN_TOKENS,
        max_tokens: int = PRODUCT_CHUNK_MAX_TOKENS,
    ) -> None:
        if min_tokens < 0 or max_tokens <= 0 or min_tokens >= max_tokens:
            raise ValueError("product chunk token limits are invalid")
        self._token_counter = token_counter
        self._min_tokens = min_tokens
        self._max_tokens = max_tokens

    def build(
        self,
        document: ScopedDocumentIR,
        product_ids_by_model: dict[str, UUID],
    ) -> tuple[ProductKnowledgeData, ...]:
        model_to_product = self._validate_product_mapping(
            document.models,
            product_ids_by_model,
        )
        extractor = ProductSpecificationExtractor(document.models)
        sections_by_model: dict[str, list[SectionUnit]] = {
            model: [] for model in document.models
        }
        specifications_by_model: dict[str, list[ProductSpecificationData]] = {
            model: [] for model in document.models
        }
        heading_stack: list[HeadingFrame] = []
        bodies: dict[str, list[str]] = {model: [] for model in document.models}
        body_references: dict[str, list[ProductSourceReference]] = {
            model: [] for model in document.models
        }

        def flush_section() -> None:
            heading_path = tuple(frame.text for frame in heading_stack)
            heading_refs = tuple(
                reference
                for frame in heading_stack
                for reference in frame.source_refs
            )
            for model in document.models:
                if not bodies[model]:
                    continue
                sections_by_model[model].append(
                    SectionUnit(
                        heading_path=heading_path,
                        body="\n".join(bodies[model]),
                        source_refs=self._deduplicate_references(
                            heading_refs + tuple(body_references[model])
                        ),
                    )
                )
            for model in document.models:
                bodies[model].clear()
                body_references[model].clear()

        for page in document.pages:
            for block in page.blocks:
                if block.type is DocumentBlockType.TITLE:
                    flush_section()
                    effective_level = block.level or PRODUCT_CHUNK_DEFAULT_HEADING_LEVEL
                    while heading_stack and heading_stack[-1].level >= effective_level:
                        heading_stack.pop()
                    heading_stack.append(
                        HeadingFrame(
                            level=effective_level,
                            text=block.text.strip(),
                            source_refs=self._block_references(
                                block,
                                physical_page_number=page.physical_page_number,
                            ),
                        )
                    )
                    continue
                if block.type not in VISIBLE_BODY_TYPES or not block.text.strip():
                    continue
                extraction = extractor.extract(
                    block,
                    physical_page_number=page.physical_page_number,
                )
                block_refs = self._block_references(
                    block,
                    physical_page_number=page.physical_page_number,
                )
                for model, text in extraction.text_by_model.items():
                    if text.strip():
                        bodies[model].append(text.strip())
                        body_references[model].extend(block_refs)
                for model, items in extraction.specifications_by_model.items():
                    specifications_by_model[model].extend(items)
        flush_section()

        knowledge: list[ProductKnowledgeData] = []
        for model in document.models:
            units = sections_by_model[model]
            if not units:
                raise ValueError("document model does not contain usable product content")
            rendered_chunks = self._chunk_units(units)
            semantics = tuple(
                ProductSemanticTextData(
                    sequence_no=position,
                    semantic_text=text,
                    source_refs=source_refs,
                )
                for position, (text, source_refs) in enumerate(
                    rendered_chunks,
                    start=1,
                )
            )
            knowledge.append(
                ProductKnowledgeData(
                    product_id=model_to_product[model],
                    semantic_texts=semantics,
                    specifications=extractor.resolve_conflicts(
                        tuple(specifications_by_model[model])
                    ),
                )
            )
        return tuple(knowledge)

    def _chunk_units(
        self,
        units: list[SectionUnit],
    ) -> tuple[tuple[str, tuple[ProductSourceReference, ...]], ...]:
        expanded: deque[SectionUnit] = deque()
        for unit in units:
            expanded.extend(self._expand_oversized_unit(unit))

        output: list[tuple[str, tuple[ProductSourceReference, ...]]] = []
        current: list[SectionUnit] = [expanded.popleft()]
        while expanded:
            current_text = self._render_units(current)
            if self._token_counter.count(current_text) > self._min_tokens:
                output.append((current_text, self._unit_references(current)))
                current = [expanded.popleft()]
                continue

            next_unit = expanded[0]
            candidate = self._render_units([*current, next_unit])
            if self._token_counter.count(candidate) <= self._max_tokens:
                current.append(expanded.popleft())
                continue

            split = self._split_unit_once(next_unit)
            if split is None:
                output.append((current_text, self._unit_references(current)))
                current = [expanded.popleft()]
                continue
            expanded.popleft()
            split_units: list[SectionUnit] = []
            for part in split:
                split_units.extend(self._expand_oversized_unit(part))
            for part in reversed(split_units):
                expanded.appendleft(part)

        output.append(
            (self._render_units(current), self._unit_references(current))
        )
        return tuple(output)

    def _expand_oversized_unit(self, unit: SectionUnit) -> tuple[SectionUnit, ...]:
        if self._token_counter.count(self._render_unit(unit)) <= self._max_tokens:
            return (unit,)
        split = self._split_unit_once(unit)
        if split is None:
            # 单个完整句或标题路径本身无法安全切分时，按业务约定保留超限块。
            return (unit,)
        return tuple(
            expanded
            for part in split
            for expanded in self._expand_oversized_unit(part)
        )

    def _split_unit_once(
        self,
        unit: SectionUnit,
    ) -> tuple[SectionUnit, SectionUnit] | None:
        boundary = self._sentence_boundary_near_middle(unit.body)
        if boundary is None:
            return None
        return (
            SectionUnit(
                heading_path=unit.heading_path,
                body=unit.body[:boundary],
                source_refs=unit.source_refs,
            ),
            SectionUnit(
                heading_path=unit.heading_path,
                body=unit.body[boundary:],
                source_refs=unit.source_refs,
            ),
        )

    @staticmethod
    def _sentence_boundary_near_middle(body: str) -> int | None:
        if len(body) < 2:
            return None
        boundaries = {match.end() for match in CHINESE_SENTENCE_END_PATTERN.finditer(body)}
        boundaries.update(match.end() for match in ENGLISH_PERIOD_END_PATTERN.finditer(body))
        boundaries.update(match.end() for match in LINE_BREAK_PATTERN.finditer(body))
        valid = sorted(boundary for boundary in boundaries if 0 < boundary < len(body))
        if not valid:
            return None
        middle = len(body) // 2
        sentence_start = max((boundary for boundary in valid if boundary <= middle), default=0)
        if sentence_start > 0:
            return sentence_start
        return min(valid, key=lambda boundary: (abs(boundary - middle), boundary))

    @staticmethod
    def _validate_product_mapping(
        models: tuple[str, ...],
        product_ids_by_model: dict[str, UUID],
    ) -> dict[str, UUID]:
        expected = {normalized_model_key(model): model for model in models}
        actual: dict[str, UUID] = {}
        for model, product_id in product_ids_by_model.items():
            key = normalized_model_key(model)
            if key in actual:
                raise ValueError("product model mapping contains duplicate models")
            actual[key] = product_id
        if set(expected) != set(actual):
            raise ValueError("products must match document model whitelist exactly")
        return {model: actual[normalized_model_key(model)] for model in models}

    @staticmethod
    def _render_unit(unit: SectionUnit) -> str:
        path = PRODUCT_CHUNK_HEADING_SEPARATOR.join(unit.heading_path)
        return (
            f"{PRODUCT_CHUNK_HEADING_LABEL}{path}\n"
            f"{PRODUCT_CHUNK_BODY_LABEL}\n{unit.body}"
        )

    @classmethod
    def _render_units(cls, units: list[SectionUnit]) -> str:
        return PRODUCT_CHUNK_SECTION_SEPARATOR.join(
            cls._render_unit(unit) for unit in units
        )

    @staticmethod
    def _unit_references(
        units: list[SectionUnit],
    ) -> tuple[ProductSourceReference, ...]:
        return ProductKnowledgeChunker._deduplicate_references(
            tuple(reference for unit in units for reference in unit.source_refs)
        )

    @staticmethod
    def _block_references(
        block: ScopedDocumentBlock,
        *,
        physical_page_number: int | None,
    ) -> tuple[ProductSourceReference, ...]:
        return tuple(
            ProductSourceReference(
                block_id=reference.block_id,
                source_pointer=reference.source.source_pointer,
                physical_page_number=(
                    reference.source.mineru_page_idx + 1
                    if reference.source.mineru_page_idx is not None
                    else physical_page_number
                ),
            )
            for reference in block.source_blocks
        )

    @staticmethod
    def _deduplicate_references(
        references: tuple[ProductSourceReference, ...],
    ) -> tuple[ProductSourceReference, ...]:
        seen: set[tuple[object, ...]] = set()
        ordered: list[ProductSourceReference] = []
        for reference in references:
            key = (
                reference.block_id,
                reference.source_pointer,
                reference.physical_page_number,
                reference.table_row,
                reference.table_column,
            )
            if key in seen:
                continue
            seen.add(key)
            ordered.append(reference)
        return tuple(ordered)
