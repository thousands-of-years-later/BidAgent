from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
)


DOCUMENT_IR_SCHEMA_VERSION = "2.0"
MINERU_PARSER_NAME = "MinerU"
CONTENT_LIST_ARTIFACT_NAME = "content_list.json"
MIDDLE_JSON_ARTIFACT_NAME = "middle.json"
TABLE_CAPTION_FIELD = "table_caption"
TABLE_CAPTION_BLOCK_SUFFIX = "tc"


class MinerUDocumentIRNormalizer:
    """把 MinerU 官方 API 的布局与内容 JSON 转换成稳定业务契约。"""

    def normalize(
        self,
        *,
        document_id: str,
        content_list: list[dict[str, Any]],
        middle_json: dict[str, Any],
        parser_version: str,
        parser_backend: str,
    ) -> DocumentIR:
        if not parser_version.strip():
            raise ValueError("MinerU parser version must not be blank")
        if not parser_backend.strip():
            raise ValueError("MinerU parser backend must not be blank")
        pdf_info = middle_json.get("pdf_info")
        if not isinstance(pdf_info, list) or not pdf_info:
            raise ValueError("MinerU middle JSON must contain at least one page")

        pages_by_index = self._validate_pages(pdf_info)
        blocks_by_page: dict[int, list[DocumentBlock]] = {
            page_idx: [] for page_idx in pages_by_index
        }
        printed_labels: dict[int, set[str]] = {
            page_idx: set() for page_idx in pages_by_index
        }
        self._append_content_list_blocks(
            content_list,
            blocks_by_page,
            printed_labels,
        )
        self._append_index_blocks(pdf_info, blocks_by_page)

        pages = tuple(
            DocumentPage(
                document_order=page_idx + 1,
                physical_page_number=page_idx + 1,
                printed_page_label=self._unique_label(printed_labels[page_idx]),
                blocks=tuple(blocks_by_page[page_idx]),
            )
            for page_idx in sorted(pages_by_index)
        )
        return DocumentIR(
            schema_version=DOCUMENT_IR_SCHEMA_VERSION,
            document_id=document_id,
            parser_name=MINERU_PARSER_NAME,
            # SaaS layout.json 不保证返回开源版的版本元字段，因此由客户端提供。
            parser_version=parser_version,
            parser_backend=parser_backend,
            pages=pages,
        )

    @staticmethod
    def _validate_pages(pdf_info: list[object]) -> dict[int, dict[str, Any]]:
        pages_by_index: dict[int, dict[str, Any]] = {}
        for expected_index, page in enumerate(pdf_info):
            if not isinstance(page, dict):
                raise ValueError("MinerU page must be an object")
            page_idx = page.get("page_idx")
            if not isinstance(page_idx, int) or page_idx < 0:
                raise ValueError("MinerU page_idx must be a non-negative integer")
            if page_idx in pages_by_index:
                raise ValueError("MinerU page_idx must be unique")
            pages_by_index[page_idx] = page
            # 统一结构要求物理页连续，避免后续把缺页误当成真实页码偏移。
            if page_idx != expected_index:
                raise ValueError("MinerU pages must be contiguous and ordered")
        return pages_by_index

    def _append_content_list_blocks(
        self,
        content_list: list[dict[str, Any]],
        blocks_by_page: dict[int, list[DocumentBlock]],
        printed_labels: dict[int, set[str]],
    ) -> None:
        if not isinstance(content_list, list):
            raise ValueError("MinerU content list must be an array")
        for content_index, item in enumerate(content_list):
            if not isinstance(item, dict):
                raise ValueError("MinerU content item must be an object")
            page_idx = item.get("page_idx")
            if not isinstance(page_idx, int) or page_idx not in blocks_by_page:
                raise ValueError("MinerU content item references an unknown page")
            block_type, level = self._map_content_type(item)
            if block_type is DocumentBlockType.TABLE:
                # MinerU 把视觉上位于参数表上方的“附表X：设备名”保存在
                # table_caption，而 table_body 只含网格。若丢弃 caption，PDF 会直接
                # 越过最高优先级附表路径。表题必须作为独立 TEXT 放在原表之前，
                # 同时保留精确 JSON 指针，不能把它拼进表格 HTML 破坏逻辑行。
                self._append_table_caption_blocks(
                    item=item,
                    content_index=content_index,
                    page_idx=page_idx,
                    blocks_by_page=blocks_by_page,
                )
            text = self._extract_content_list_text(item).strip()
            if not text and block_type not in {
                DocumentBlockType.IMAGE,
                DocumentBlockType.EQUATION,
                # 视觉表格可能没有可用 OCR 文本；保留原页 bbox 与来源供裁剪或复核。
                DocumentBlockType.TABLE,
            }:
                continue
            block = DocumentBlock(
                id=f"p{page_idx + 1:04d}-cl{content_index:04d}",
                type=block_type,
                text=text,
                level=level,
                bbox=self._parse_bbox(item.get("bbox")),
                source=DocumentBlockSource(
                    artifact=CONTENT_LIST_ARTIFACT_NAME,
                    source_pointer=f"/{content_index}",
                    mineru_page_idx=page_idx,
                ),
            )
            blocks_by_page[page_idx].append(block)
            if block_type is DocumentBlockType.PAGE_NUMBER and text:
                printed_labels[page_idx].add(text)

    def _append_table_caption_blocks(
        self,
        *,
        item: dict[str, Any],
        content_index: int,
        page_idx: int,
        blocks_by_page: dict[int, list[DocumentBlock]],
    ) -> None:
        """按 MinerU 原顺序保存表题；空表题不生成伪造正文块。"""
        raw_captions = item.get(TABLE_CAPTION_FIELD)
        if raw_captions is None:
            return
        if isinstance(raw_captions, str):
            captions = ((raw_captions, f"/{content_index}/{TABLE_CAPTION_FIELD}"),)
        elif isinstance(raw_captions, list) and all(
            isinstance(caption, str) for caption in raw_captions
        ):
            captions = tuple(
                (
                    caption,
                    f"/{content_index}/{TABLE_CAPTION_FIELD}/{caption_index}",
                )
                for caption_index, caption in enumerate(raw_captions)
            )
        else:
            raise ValueError("MinerU table_caption must be a string or string array")

        for caption_index, (raw_caption, source_pointer) in enumerate(captions):
            caption = raw_caption.strip()
            if not caption:
                continue
            blocks_by_page[page_idx].append(
                DocumentBlock(
                    id=(
                        f"p{page_idx + 1:04d}-cl{content_index:04d}-"
                        f"{TABLE_CAPTION_BLOCK_SUFFIX}{caption_index:04d}"
                    ),
                    type=DocumentBlockType.TEXT,
                    text=caption,
                    bbox=self._parse_bbox(item.get("bbox")),
                    source=DocumentBlockSource(
                        artifact=CONTENT_LIST_ARTIFACT_NAME,
                        source_pointer=source_pointer,
                        mineru_page_idx=page_idx,
                    ),
                )
            )

    def _append_index_blocks(
        self,
        pdf_info: list[dict[str, Any]],
        blocks_by_page: dict[int, list[DocumentBlock]],
    ) -> None:
        for page_position, page in enumerate(pdf_info):
            page_idx = int(page["page_idx"])
            para_blocks = page.get("para_blocks") or []
            if not isinstance(para_blocks, list):
                raise ValueError("MinerU para_blocks must be an array")
            base_pointer = f"/pdf_info/{page_position}/para_blocks"
            index_blocks = list(self._find_index_blocks(para_blocks, base_pointer))
            for index_position, (block, json_pointer) in enumerate(index_blocks):
                text = "\n".join(self._collect_span_text(block)).strip()
                if not text:
                    continue
                blocks_by_page[page_idx].append(
                    DocumentBlock(
                        id=f"p{page_idx + 1:04d}-mi{index_position:04d}",
                        type=DocumentBlockType.INDEX,
                        text=text,
                        bbox=self._parse_bbox(block.get("bbox")),
                        source=DocumentBlockSource(
                            artifact=MIDDLE_JSON_ARTIFACT_NAME,
                            source_pointer=json_pointer,
                            mineru_page_idx=page_idx,
                        ),
                    )
                )

    def _find_index_blocks(
        self,
        value: object,
        json_pointer: str,
    ) -> Iterable[tuple[dict[str, Any], str]]:
        """递归寻找 MinerU 可能嵌套在列表容器内的目录块。"""
        if isinstance(value, dict):
            if value.get("type") == "index":
                yield value, json_pointer
                return
            for key, nested_value in value.items():
                escaped_key = key.replace("~", "~0").replace("/", "~1")
                yield from self._find_index_blocks(
                    nested_value,
                    f"{json_pointer}/{escaped_key}",
                )
        elif isinstance(value, list):
            for index, nested_value in enumerate(value):
                yield from self._find_index_blocks(
                    nested_value,
                    f"{json_pointer}/{index}",
                )

    @staticmethod
    def _map_content_type(
        item: dict[str, Any],
    ) -> tuple[DocumentBlockType, int | None]:
        content_type = item.get("type")
        text_level = item.get("text_level")
        if content_type == "text" and isinstance(text_level, int) and text_level > 0:
            return DocumentBlockType.TITLE, text_level
        mapping = {
            "text": DocumentBlockType.TEXT,
            "table": DocumentBlockType.TABLE,
            "list": DocumentBlockType.LIST,
            "page_number": DocumentBlockType.PAGE_NUMBER,
            "image": DocumentBlockType.IMAGE,
            "equation": DocumentBlockType.EQUATION,
        }
        return mapping.get(content_type, DocumentBlockType.OTHER), None

    @staticmethod
    def _extract_content_list_text(item: dict[str, Any]) -> str:
        for field_name in ("text", "table_body", "code_body", "content"):
            value = item.get(field_name)
            if isinstance(value, str):
                return value
        list_items = item.get("list_items")
        if isinstance(list_items, list):
            return "\n".join(str(value) for value in list_items)
        return ""

    def _collect_span_text(self, value: object) -> Iterable[str]:
        if isinstance(value, dict):
            content = value.get("content")
            if isinstance(content, str):
                yield content
            for nested_value in value.values():
                if nested_value is content:
                    continue
                yield from self._collect_span_text(nested_value)
        elif isinstance(value, list):
            for nested_value in value:
                yield from self._collect_span_text(nested_value)

    @staticmethod
    def _parse_bbox(value: object) -> tuple[float, float, float, float] | None:
        if not isinstance(value, list) or len(value) != 4:
            return None
        if not all(isinstance(coordinate, int | float) for coordinate in value):
            return None
        return tuple(float(coordinate) for coordinate in value)  # type: ignore[return-value]

    @staticmethod
    def _unique_label(labels: set[str]) -> str | None:
        return next(iter(labels)) if len(labels) == 1 else None
