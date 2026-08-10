from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass

from lxml import etree, html

from app.business.product_parsing.model_scope_classifier import ConcreteModelMatcher
from app.domain.document_ir import DocumentBlockType
from app.domain.product import (
    PRODUCT_SPEC_NAME_MAX_LENGTH,
    ProductFactStatus,
    ProductSourceReference,
    ProductSpecificationData,
    normalize_product_text,
)
from app.domain.product_model_scope import ScopedDocumentBlock


TABLE_CELL_SEPARATOR = " | "
TABLE_ROW_SEPARATOR = "\n"
MARKDOWN_SEPARATOR_CELL_PATTERN = re.compile(r"^:?-{3,}:?$")
INLINE_KV_PATTERN = re.compile(
    rf"^\s*(?P<key>[^\s:：，。；;！？!?]{{1,{PRODUCT_SPEC_NAME_MAX_LENGTH}}})"
    r"\s*[:：]\s*(?P<value>\S.*)\s*$"
)
URI_SCHEMES = frozenset({"http", "https", "ftp"})
TABLE_KEY_HEADERS = frozenset({"项目", "参数", "名称", "指标", "规格", "型号"})
TABLE_VALUE_HEADERS = frozenset({"值", "数值", "参数值", "内容", "说明", "规格"})
MODEL_DECORATION_PATTERN = re.compile(r"^[\s:：/\\|,，、;；()（）\[\]【】_-]+|[\s:：/\\|,，、;；()（）\[\]【】_-]+$")


@dataclass(frozen=True, slots=True)
class ParsedTableRow:
    """保留逻辑表格行号的简单矩形行。"""

    index: int
    cells: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProductBlockExtraction:
    """一个派生 JSON 块按白名单型号路由后的文本与参数。"""

    text_by_model: dict[str, str]
    specifications_by_model: dict[str, tuple[ProductSpecificationData, ...]]


class ProductSpecificationExtractor:
    """从普通文本和三类确定性表格中提取可追溯 KV 参数。"""

    def __init__(self, models: tuple[str, ...]) -> None:
        self._matcher = ConcreteModelMatcher(models)
        self._models = self._matcher.models

    def extract(
        self,
        block: ScopedDocumentBlock,
        *,
        physical_page_number: int | None,
    ) -> ProductBlockExtraction:
        if block.type is DocumentBlockType.TABLE:
            return self._extract_table(block, physical_page_number)
        return self._extract_visible_text(block, physical_page_number)

    def resolve_conflicts(
        self,
        specifications: tuple[ProductSpecificationData, ...],
    ) -> tuple[ProductSpecificationData, ...]:
        """同键同值合并证据；同键存在多个值时完整保留并标记冲突。"""
        grouped: dict[str, list[ProductSpecificationData]] = {}
        key_order: list[str] = []
        for specification in specifications:
            normalized_key = self._comparison_text(specification.spec_name)
            if normalized_key not in grouped:
                grouped[normalized_key] = []
                key_order.append(normalized_key)
            grouped[normalized_key].append(specification)

        resolved: list[ProductSpecificationData] = []
        for normalized_key in key_order:
            unique_values: dict[str, ProductSpecificationData] = {}
            value_order: list[str] = []
            for specification in grouped[normalized_key]:
                value_key = self._value_key(specification)
                existing = unique_values.get(value_key)
                if existing is None:
                    unique_values[value_key] = specification
                    value_order.append(value_key)
                    continue
                unique_values[value_key] = existing.model_copy(
                    update={
                        "source_refs": self._deduplicate_references(
                            existing.source_refs + specification.source_refs
                        )
                    }
                )
            fact_status = (
                ProductFactStatus.CONFLICT
                if len(value_order) > 1
                else ProductFactStatus.CONFIRMED
            )
            resolved.extend(
                unique_values[value_key].model_copy(
                    update={"fact_status": fact_status}
                )
                for value_key in value_order
            )
        return tuple(resolved)

    def _extract_visible_text(
        self,
        block: ScopedDocumentBlock,
        physical_page_number: int | None,
    ) -> ProductBlockExtraction:
        applicable = tuple(
            model for model in self._models if model in block.applicable_models
        )
        text_by_model = {
            model: block.text.strip() for model in applicable if block.text.strip()
        }
        specifications: dict[str, list[ProductSpecificationData]] = {
            model: [] for model in applicable
        }
        for line in block.text.splitlines():
            match = INLINE_KV_PATTERN.fullmatch(line)
            if match is None:
                continue
            key = match.group("key").strip()
            value = match.group("value").strip()
            if self._is_false_positive(key, value):
                continue
            mentioned = self._matcher.find(key)
            targets = tuple(model for model in applicable if not mentioned or model in mentioned)
            for model in targets:
                spec_name = self._remove_models_from_key(key, mentioned)
                if not spec_name:
                    continue
                specifications[model].append(
                    ProductSpecificationData(
                        spec_name=spec_name,
                        value_text=value,
                        source_refs=self._block_references(
                            block,
                            physical_page_number=physical_page_number,
                        ),
                    )
                )
        return ProductBlockExtraction(
            text_by_model=text_by_model,
            specifications_by_model={
                model: tuple(items) for model, items in specifications.items()
            },
        )

    def _extract_table(
        self,
        block: ScopedDocumentBlock,
        physical_page_number: int | None,
    ) -> ProductBlockExtraction:
        rows = self._parse_table(block.text)
        if not rows:
            return self._unsupported_table(block, physical_page_number)

        column_models = self._model_columns(rows[0])
        if column_models:
            return self._extract_model_columns(
                block,
                rows,
                column_models,
                physical_page_number,
            )
        if len(rows[0].cells) > 2 and self._has_model_rows(rows[1:]):
            return self._extract_model_rows(block, rows, physical_page_number)
        if len(rows[0].cells) == 2:
            return self._extract_two_columns(block, rows, physical_page_number)
        return self._unsupported_table(block, physical_page_number)

    def _extract_two_columns(
        self,
        block: ScopedDocumentBlock,
        rows: tuple[ParsedTableRow, ...],
        physical_page_number: int | None,
    ) -> ProductBlockExtraction:
        has_header = self._is_two_column_header(rows[0])
        data_rows = rows[1:] if has_header else rows
        routed_rows: dict[str, list[ParsedTableRow]] = {model: [] for model in self._models}
        specifications: dict[str, list[ProductSpecificationData]] = {
            model: [] for model in self._models
        }
        for row in data_rows:
            key, value = row.cells
            mentioned = self._matcher.find(key)
            targets = mentioned or self._models
            for model in targets:
                routed_rows[model].append(row)
                spec_name = self._remove_models_from_key(key, mentioned)
                if not spec_name or not value:
                    continue
                specifications[model].append(
                    ProductSpecificationData(
                        spec_name=spec_name,
                        value_text=value,
                        source_refs=self._table_cell_references(
                            block,
                            physical_page_number=physical_page_number,
                            cells=((row.index, 0), (row.index, 1)),
                        ),
                    )
                )
        text_by_model: dict[str, str] = {}
        for model, selected in routed_rows.items():
            if not selected:
                continue
            rendered = ((rows[0],) if has_header else ()) + tuple(selected)
            text_by_model[model] = self._render_table(rendered)
        return ProductBlockExtraction(
            text_by_model=text_by_model,
            specifications_by_model={
                model: tuple(items) for model, items in specifications.items()
            },
        )

    def _extract_model_columns(
        self,
        block: ScopedDocumentBlock,
        rows: tuple[ParsedTableRow, ...],
        column_models: dict[int, str],
        physical_page_number: int | None,
    ) -> ProductBlockExtraction:
        text_by_model: dict[str, str] = {}
        specifications: dict[str, list[ProductSpecificationData]] = {
            model: [] for model in self._models
        }
        for column_index, model in column_models.items():
            selected_rows = [
                ParsedTableRow(
                    index=rows[0].index,
                    cells=(rows[0].cells[0], rows[0].cells[column_index]),
                )
            ]
            for row in rows[1:]:
                key = row.cells[0]
                value = row.cells[column_index]
                if not key and not value:
                    continue
                selected_rows.append(
                    ParsedTableRow(index=row.index, cells=(key, value))
                )
                if key and value:
                    specifications[model].append(
                        ProductSpecificationData(
                            spec_name=key,
                            value_text=value,
                            source_refs=self._table_cell_references(
                                block,
                                physical_page_number=physical_page_number,
                                cells=((row.index, 0), (row.index, column_index)),
                            ),
                        )
                    )
            if len(selected_rows) > 1:
                text_by_model[model] = self._render_table(tuple(selected_rows))
        return ProductBlockExtraction(
            text_by_model=text_by_model,
            specifications_by_model={
                model: tuple(items) for model, items in specifications.items()
            },
        )

    def _extract_model_rows(
        self,
        block: ScopedDocumentBlock,
        rows: tuple[ParsedTableRow, ...],
        physical_page_number: int | None,
    ) -> ProductBlockExtraction:
        header = rows[0]
        routed_rows: dict[str, list[ParsedTableRow]] = {model: [] for model in self._models}
        specifications: dict[str, list[ProductSpecificationData]] = {
            model: [] for model in self._models
        }
        for row in rows[1:]:
            mentioned = self._matcher.find(row.cells[0])
            targets = mentioned or self._models
            for model in targets:
                routed_rows[model].append(row)
                for column_index in range(1, len(header.cells)):
                    spec_name = header.cells[column_index]
                    value = row.cells[column_index]
                    if not spec_name or not value:
                        continue
                    specifications[model].append(
                        ProductSpecificationData(
                            spec_name=spec_name,
                            value_text=value,
                            source_refs=self._table_cell_references(
                                block,
                                physical_page_number=physical_page_number,
                                cells=(
                                    (header.index, column_index),
                                    (row.index, column_index),
                                ),
                            ),
                        )
                    )
        text_by_model = {
            model: self._render_table((header, *selected))
            for model, selected in routed_rows.items()
            if selected
        }
        return ProductBlockExtraction(
            text_by_model=text_by_model,
            specifications_by_model={
                model: tuple(items) for model, items in specifications.items()
            },
        )

    def _unsupported_table(
        self,
        block: ScopedDocumentBlock,
        physical_page_number: int | None,
    ) -> ProductBlockExtraction:
        applicable = tuple(
            model for model in self._models if model in block.applicable_models
        )
        return ProductBlockExtraction(
            text_by_model={model: block.text.strip() for model in applicable},
            specifications_by_model={model: () for model in applicable},
        )

    @staticmethod
    def _parse_table(text: str) -> tuple[ParsedTableRow, ...]:
        stripped = text.strip()
        if not stripped:
            return ()
        if "<table" in stripped.casefold():
            return ProductSpecificationExtractor._parse_html_table(stripped)
        return ProductSpecificationExtractor._parse_pipe_table(stripped)

    @staticmethod
    def _parse_html_table(text: str) -> tuple[ParsedTableRow, ...]:
        try:
            root = html.fromstring(text)
        except (etree.ParserError, ValueError):
            return ()
        table = root if root.tag.casefold() == "table" else root.find(".//table")
        if table is None:
            return ()
        rows: list[ParsedTableRow] = []
        width: int | None = None
        for row_index, row in enumerate(table.xpath(".//tr")):
            cells = row.xpath("./th|./td")
            if not cells or any(
                cell.get("rowspan", "1") != "1" or cell.get("colspan", "1") != "1"
                for cell in cells
            ):
                return ()
            values = tuple(
                normalize_product_text(cell.text_content()) for cell in cells
            )
            width = width or len(values)
            if len(values) != width:
                return ()
            rows.append(ParsedTableRow(index=row_index, cells=values))
        return tuple(rows) if len(rows) >= 1 else ()

    @staticmethod
    def _parse_pipe_table(text: str) -> tuple[ParsedTableRow, ...]:
        rows: list[ParsedTableRow] = []
        width: int | None = None
        logical_index = 0
        for line in text.splitlines():
            stripped_line = line.strip().strip("|")
            if "|" not in stripped_line:
                return ()
            cells = tuple(cell.strip() for cell in stripped_line.split("|"))
            if all(MARKDOWN_SEPARATOR_CELL_PATTERN.fullmatch(cell) for cell in cells):
                continue
            width = width or len(cells)
            if len(cells) != width or width < 2:
                return ()
            rows.append(ParsedTableRow(index=logical_index, cells=cells))
            logical_index += 1
        return tuple(rows)

    def _model_columns(self, header: ParsedTableRow) -> dict[int, str]:
        columns: dict[int, str] = {}
        for column_index, cell in enumerate(header.cells[1:], start=1):
            mentioned = self._matcher.find(cell)
            if len(mentioned) == 1:
                columns[column_index] = mentioned[0]
        return columns

    def _has_model_rows(self, rows: tuple[ParsedTableRow, ...]) -> bool:
        return any(self._matcher.find(row.cells[0]) for row in rows)

    @staticmethod
    def _is_two_column_header(row: ParsedTableRow) -> bool:
        key = normalize_product_text(row.cells[0]).casefold()
        value = normalize_product_text(row.cells[1]).casefold()
        return key in TABLE_KEY_HEADERS and value in TABLE_VALUE_HEADERS

    @staticmethod
    def _render_table(rows: tuple[ParsedTableRow, ...]) -> str:
        return TABLE_ROW_SEPARATOR.join(
            TABLE_CELL_SEPARATOR.join(row.cells) for row in rows
        )

    def _remove_models_from_key(
        self,
        key: str,
        mentioned: tuple[str, ...],
    ) -> str:
        result = key
        for model in mentioned:
            result = re.sub(re.escape(model), "", result, flags=re.IGNORECASE)
        return MODEL_DECORATION_PATTERN.sub("", result).strip()

    @staticmethod
    def _is_false_positive(key: str, value: str) -> bool:
        normalized_key = unicodedata.normalize("NFKC", key).casefold()
        if normalized_key.isdecimal():
            return True
        return normalized_key in URI_SCHEMES and value.startswith("//")

    @staticmethod
    def _comparison_text(value: str) -> str:
        return normalize_product_text(value).casefold()

    @staticmethod
    def _value_key(specification: ProductSpecificationData) -> str:
        if specification.value_text is not None:
            return "text:" + normalize_product_text(specification.value_text).casefold()
        return "json:" + json.dumps(
            specification.value_json,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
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

    @classmethod
    def _table_cell_references(
        cls,
        block: ScopedDocumentBlock,
        *,
        physical_page_number: int | None,
        cells: tuple[tuple[int, int], ...],
    ) -> tuple[ProductSourceReference, ...]:
        references: list[ProductSourceReference] = []
        for source in block.source_blocks:
            page_number = (
                source.source.mineru_page_idx + 1
                if source.source.mineru_page_idx is not None
                else physical_page_number
            )
            references.extend(
                ProductSourceReference(
                    block_id=source.block_id,
                    source_pointer=source.source.source_pointer,
                    physical_page_number=page_number,
                    table_row=row,
                    table_column=column,
                )
                for row, column in cells
            )
        return cls._deduplicate_references(tuple(references))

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
