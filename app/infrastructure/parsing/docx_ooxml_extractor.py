from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from typing import Final

from docx import Document as PythonDocxDocument
from lxml import etree

from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentSourceLocatorKind,
    TableLayoutKind,
)
from app.domain.docx_pagination import DocxPageLine, DocxPaginationEvidence
from app.shared.constants import (
    DEFAULT_DOCX_MAX_ARCHIVE_MEMBERS,
    DEFAULT_DOCX_MAX_UNCOMPRESSED_BYTES,
    DOCX_REQUIRED_ARCHIVE_MEMBERS,
)


WORD_NAMESPACE: Final = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NAMESPACES: Final = {"w": WORD_NAMESPACE}
DOCUMENT_XML_MEMBER: Final = "word/document.xml"
STYLES_XML_MEMBER: Final = "word/styles.xml"
APP_PROPERTIES_XML_MEMBER: Final = "docProps/app.xml"
EXTENDED_PROPERTIES_NAMESPACE: Final = (
    "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
)
RELATIONSHIP_SUFFIX: Final = ".rels"
XML_SUFFIX: Final = ".xml"
DOCTYPE_MARKER: Final = b"<!DOCTYPE"
HEADING_STYLE_PATTERN: Final = re.compile(r"(?:heading|标题)\s*([1-9])", re.IGNORECASE)
TOC_STYLE_PREFIX: Final = "toc"
TOC_FIELD_MARKER: Final = "toc"
TOC_STYLE_NAME_PATTERN: Final = re.compile(
    r"^(?:toc|contents|目录)\d*$",
    re.IGNORECASE,
)
STATIC_TOC_MARKER_PATTERN: Final = re.compile(r"^\s*目\s*录\s*$")
STATIC_TOC_ENTRY_PATTERN: Final = re.compile(
    r"^\s*(?P<heading>.+?)\s*(?:\.{2,}|…{2,}|·{2,})\s*\d+\s*$"
)
STATIC_TOC_WHITESPACE_PATTERN: Final = re.compile(r"\s+")
STATIC_HEADING_NUMBER_PATTERN: Final = re.compile(
    r"^(?P<numbering>(?:\d+|[A-Z])(?:\.\d+)*)(?:[.、])?",
    re.IGNORECASE,
)
LIST_SEPARATOR: Final = "\n"
TABLE_CELL_SEPARATOR: Final = " | "
TABLE_ROW_BORDER: Final = "|"
DEFAULT_TABLE_GRID_SPAN: Final = 1
EMPTY_TABLE_GRID_EDGE: Final = 0
VERTICAL_MERGE_RESTART: Final = "restart"
OOXML_OUTLINE_LEVEL_OFFSET: Final = 1
MAX_HEADING_LEVEL: Final = 9
MAX_FALLBACK_HEADING_CHARACTERS: Final = 60
MAX_STATIC_TOC_PREAMBLE_BLOCKS: Final = 3
MIN_STATIC_HEADING_IDENTITY_CHARACTERS: Final = 2
DECIMAL_HEADING_PATTERN: Final = re.compile(
    r"^\s*(?P<numbering>\d{1,2}(?:[.．]\d{1,2}){0,4})(?:[、.．]|\s)"
)
CHINESE_CHAPTER_HEADING_PATTERN: Final = re.compile(
    r"^\s*第[一二三四五六七八九十百零〇]+[章节]\s*"
)
CHINESE_ENUMERATED_HEADING_PATTERN: Final = re.compile(
    r"^\s*[一二三四五六七八九十]+、\s*"
)
PARENTHESIZED_HEADING_PATTERN: Final = re.compile(
    r"^\s*[（(](?P<numbering>\d{1,2})[）)]\s*"
)
PAGE_BREAK_TYPE: Final = "page"
CONTINUOUS_SECTION_TYPE: Final = "continuous"
OOXML_FALSE_VALUES: Final = frozenset({"0", "false", "off", "no"})


@dataclass(frozen=True, slots=True)
class DocxExtractionResult:
    """DOCX 正文中按 XML 文档顺序排列的可追溯内容块。"""

    blocks: tuple[DocumentBlock, ...]


@dataclass(frozen=True, slots=True)
class DocxStyleCatalog:
    """从 styles.xml 提取的标题级别与目录段落样式。"""

    heading_levels: dict[str, int]
    toc_levels: dict[str, int]


class DocxOOXMLExtractor:
    """使用 python-docx 校验包，并用受限 OOXML 读取标题、目录和正文。"""

    def __init__(
        self,
        *,
        max_archive_members: int = DEFAULT_DOCX_MAX_ARCHIVE_MEMBERS,
        max_uncompressed_bytes: int = DEFAULT_DOCX_MAX_UNCOMPRESSED_BYTES,
    ) -> None:
        self._max_archive_members = max_archive_members
        self._max_uncompressed_bytes = max_uncompressed_bytes

    def extract(self, stream: io.BufferedIOBase | io.BytesIO) -> DocxExtractionResult:
        """读取已校验 DOCX，不执行外部关系、宏或网络请求。"""
        source = self._read_validated_source(stream)
        with zipfile.ZipFile(io.BytesIO(source)) as archive:
            body_root = self._parse_xml(archive.read(DOCUMENT_XML_MEMBER))
            style_catalog = self._read_style_catalog(archive)

        body = body_root.find("w:body", namespaces=NAMESPACES)
        if body is None:
            raise ValueError("DOCX document XML must contain a body")

        blocks: list[DocumentBlock] = []
        static_toc_active = False
        static_toc_entries_seen = False
        static_toc_preamble_blocks = 0
        for element in self._iter_body_elements(body):
            if self._is_static_toc_marker(element):
                block = self._to_document_block(
                    element,
                    style_catalog,
                    len(blocks),
                )
                if block is not None:
                    blocks.append(block)
                static_toc_active = True
                static_toc_entries_seen = False
                static_toc_preamble_blocks = 0
                continue

            if static_toc_active:
                static_index_blocks = self._static_toc_blocks(
                    element,
                    len(blocks),
                )
                if static_index_blocks:
                    blocks.extend(static_index_blocks)
                    static_toc_entries_seen = True
                    continue

            block = self._to_document_block(
                element,
                style_catalog,
                len(blocks),
            )
            if block is not None:
                blocks.append(block)
                if static_toc_active and not static_toc_entries_seen:
                    # 转换工具可能在“目录”和目录表格之间插入“精选”等短文本。
                    # 只允许有限个前导块，防止错误目录标记污染后续整篇正文。
                    static_toc_preamble_blocks += 1
                    if static_toc_preamble_blocks <= MAX_STATIC_TOC_PREAMBLE_BLOCKS:
                        continue
                if static_toc_active:
                    static_toc_active = False
        if not blocks:
            raise ValueError("DOCX body does not contain usable content")
        return DocxExtractionResult(
            blocks=tuple(self._promote_static_toc_targets(blocks))
        )

    def extract_paginated_lines(
        self,
        stream: io.BufferedIOBase | io.BytesIO,
    ) -> DocxPaginationEvidence:
        """提取带字符偏移的正文行，并独立诊断本地分页证据。"""
        source = self._read_validated_source(stream)
        with zipfile.ZipFile(io.BytesIO(source)) as archive:
            body_root = self._parse_xml(archive.read(DOCUMENT_XML_MEMBER))
            declared_page_count = self._declared_page_count(archive)

        body = body_root.find("w:body", namespaces=NAMESPACES)
        if body is None:
            raise ValueError("DOCX document XML must contain a body")

        has_rendered_page_break = body.find(
            ".//w:lastRenderedPageBreak",
            namespaces=NAMESPACES,
        ) is not None
        page_number = 1
        character_offset = 0
        content_seen = False
        lines: list[DocxPageLine] = []
        for element in self._iter_body_elements(body):
            if (
                not has_rendered_page_break
                and self._paragraph_starts_new_page(element)
                and content_seen
            ):
                page_number += 1

            if element.tag == f"{{{WORD_NAMESPACE}}}p":
                paragraph_lines, page_number, character_offset = (
                    self._paragraph_paginated_lines(
                        element,
                        page_number,
                        character_offset,
                    )
                )
                lines.extend(paragraph_lines)
            elif element.tag == f"{{{WORD_NAMESPACE}}}tbl":
                table_lines, page_number, character_offset = (
                    self._table_paginated_lines(
                        element,
                        page_number,
                        character_offset,
                    )
                )
                lines.extend(table_lines)

            if lines:
                content_seen = True
            if (
                not has_rendered_page_break
                and self._paragraph_ends_section_page(element)
            ):
                page_number += 1

        pagination_reliable = self._pagination_is_reliable(
            declared_page_count=declared_page_count,
            computed_page_count=page_number,
            has_rendered_page_break=has_rendered_page_break,
        )
        return DocxPaginationEvidence(
            lines=tuple(lines),
            pagination_reliable=pagination_reliable,
        )

    def _read_validated_source(
        self,
        stream: io.BufferedIOBase | io.BytesIO,
    ) -> bytes:
        stream.seek(0)
        source = stream.read()
        if not isinstance(source, bytes) or not source:
            raise ValueError("DOCX source must not be empty")
        self._validate_archive(source)
        # python-docx 提供包级兼容性校验；具体顺序和目录锚点由 OOXML 保留。
        PythonDocxDocument(io.BytesIO(source))
        return source

    def _declared_page_count(self, archive: zipfile.ZipFile) -> int | None:
        """读取 Word 保存时写入的总页数；该值只作为分页完整性辅助证据。"""
        if APP_PROPERTIES_XML_MEMBER not in archive.namelist():
            return None
        root = self._parse_xml(archive.read(APP_PROPERTIES_XML_MEMBER))
        pages = root.find(f"{{{EXTENDED_PROPERTIES_NAMESPACE}}}Pages")
        if pages is None or pages.text is None:
            return None
        value = pages.text.strip()
        if not value.isdigit() or int(value) < 1:
            return None
        return int(value)

    def _paragraph_paginated_lines(
        self,
        paragraph: etree._Element,
        initial_page_number: int,
        initial_character_offset: int,
    ) -> tuple[list[DocxPageLine], int, int]:
        """按节点顺序保留 Tab/换行，并累计物理页与正文字符偏移。"""
        page_number = initial_page_number
        character_offset = initial_character_offset
        text_parts: list[str] = []
        lines: list[DocxPageLine] = []
        source_pointer = self._ooxml_path(paragraph)
        page_break_without_text = False

        def flush_line() -> None:
            nonlocal character_offset
            raw_text = "".join(text_parts)
            text_parts.clear()
            text = raw_text.strip()
            if text:
                leading_character_count = len(raw_text) - len(raw_text.lstrip())
                character_start_offset = (
                    character_offset + leading_character_count
                )
                lines.append(
                    DocxPageLine(
                        physical_page_number=page_number,
                        text=text,
                        source_pointer=source_pointer,
                        character_start_offset=character_start_offset,
                        character_end_offset=(
                            character_start_offset + len(text)
                        ),
                    )
                )
            # 无论是否为空行，都用一个换行符保留逻辑行在全文中的位置。
            character_offset += len(raw_text) + len(LIST_SEPARATOR)

        for node in paragraph.iter():
            local_name = etree.QName(node).localname
            if local_name == "t" and not self._inside_deleted_text(node):
                if node.text:
                    text_parts.append(node.text)
                    page_break_without_text = False
                continue
            if local_name == "tab":
                text_parts.append("\t")
                page_break_without_text = False
                continue
            if local_name in {"cr", "br"}:
                break_type = node.get(f"{{{WORD_NAMESPACE}}}type")
                flush_line()
                if local_name == "br" and break_type == PAGE_BREAK_TYPE:
                    if not page_break_without_text:
                        page_number += 1
                    page_break_without_text = True
                continue
            if local_name == "lastRenderedPageBreak":
                flush_line()
                if not page_break_without_text:
                    page_number += 1
                page_break_without_text = True

        flush_line()
        return lines, page_number, character_offset

    def _table_paginated_lines(
        self,
        table: etree._Element,
        initial_page_number: int,
        initial_character_offset: int,
    ) -> tuple[list[DocxPageLine], int, int]:
        """目录转为表格时以行为单位累计文字位置和表格内分页节点。"""
        page_number = initial_page_number
        character_offset = initial_character_offset
        lines: list[DocxPageLine] = []
        for row in table.findall("./w:tr", namespaces=NAMESPACES):
            raw_row_text = " ".join(
                text
                for cell in row.findall("./w:tc", namespaces=NAMESPACES)
                if (text := self._raw_visible_text(cell)).strip()
            )
            row_text = raw_row_text.strip()
            if row_text:
                leading_character_count = len(raw_row_text) - len(
                    raw_row_text.lstrip()
                )
                character_start_offset = (
                    character_offset + leading_character_count
                )
                lines.append(
                    DocxPageLine(
                        physical_page_number=page_number,
                        text=row_text,
                        source_pointer=self._ooxml_path(row),
                        character_start_offset=character_start_offset,
                        character_end_offset=(
                            character_start_offset + len(row_text)
                        ),
                    )
                )
            # 空表格行同样是一个逻辑行；首尾空格也必须占用全文字符额度。
            character_offset += len(raw_row_text) + len(LIST_SEPARATOR)
            row_page_breaks = len(
                row.findall(".//w:lastRenderedPageBreak", namespaces=NAMESPACES)
            ) + len(
                row.xpath(
                    ".//w:br[@w:type=$page_type]",
                    namespaces=NAMESPACES,
                    page_type=PAGE_BREAK_TYPE,
                )
            )
            page_number += row_page_breaks
        return lines, page_number, character_offset

    @staticmethod
    def _inside_deleted_text(element: etree._Element) -> bool:
        return any(
            ancestor.tag == f"{{{WORD_NAMESPACE}}}del"
            for ancestor in element.iterancestors()
        )

    @classmethod
    def _paragraph_starts_new_page(cls, element: etree._Element) -> bool:
        if element.tag != f"{{{WORD_NAMESPACE}}}p":
            return False
        page_break_before = element.find(
            "w:pPr/w:pageBreakBefore",
            namespaces=NAMESPACES,
        )
        return cls._on_off_property_enabled(page_break_before)

    @staticmethod
    def _paragraph_ends_section_page(element: etree._Element) -> bool:
        if element.tag != f"{{{WORD_NAMESPACE}}}p":
            return False
        section_properties = element.find("w:pPr/w:sectPr", namespaces=NAMESPACES)
        if section_properties is None:
            return False
        section_type = section_properties.find("w:type", namespaces=NAMESPACES)
        if section_type is None:
            return True
        value = section_type.get(f"{{{WORD_NAMESPACE}}}val", "").casefold()
        return value != CONTINUOUS_SECTION_TYPE

    @staticmethod
    def _on_off_property_enabled(element: etree._Element | None) -> bool:
        if element is None:
            return False
        value = element.get(f"{{{WORD_NAMESPACE}}}val")
        return value is None or value.casefold() not in OOXML_FALSE_VALUES

    @staticmethod
    def _pagination_is_reliable(
        *,
        declared_page_count: int | None,
        computed_page_count: int,
        has_rendered_page_break: bool,
    ) -> bool:
        """评估 OOXML 分页节点能否与 Word 保存的总页数相互核对。"""
        if has_rendered_page_break:
            return True
        return (
            declared_page_count is not None
            and computed_page_count == declared_page_count
        )

    def _validate_archive(self, source: bytes) -> None:
        if not zipfile.is_zipfile(io.BytesIO(source)):
            raise ValueError("DOCX source must be a ZIP archive")
        with zipfile.ZipFile(io.BytesIO(source)) as archive:
            infos = archive.infolist()
            if len(infos) > self._max_archive_members:
                raise ValueError("DOCX archive contains too many members")
            if sum(info.file_size for info in infos) > self._max_uncompressed_bytes:
                raise ValueError("DOCX archive exceeds uncompressed size limit")
            names = frozenset(archive.namelist())
            if not DOCX_REQUIRED_ARCHIVE_MEMBERS.issubset(names):
                raise ValueError("DOCX archive is missing required members")
            for name in names:
                if name.endswith(XML_SUFFIX) or name.endswith(RELATIONSHIP_SUFFIX):
                    # 仅验证 XML；不解析、下载或执行任何外部关系目标。
                    self._parse_xml(archive.read(name))

    @staticmethod
    def _parse_xml(content: bytes) -> etree._Element:
        if DOCTYPE_MARKER in content.upper():
            raise ValueError("DOCX XML must not contain a DOCTYPE declaration")
        parser = etree.XMLParser(
            resolve_entities=False,
            no_network=True,
            huge_tree=False,
            remove_comments=False,
        )
        try:
            return etree.fromstring(content, parser=parser)
        except etree.XMLSyntaxError as error:
            raise ValueError("DOCX contains malformed XML") from error

    def _read_style_catalog(
        self,
        archive: zipfile.ZipFile,
    ) -> DocxStyleCatalog:
        if STYLES_XML_MEMBER not in archive.namelist():
            return DocxStyleCatalog(heading_levels={}, toc_levels={})
        root = self._parse_xml(archive.read(STYLES_XML_MEMBER))
        levels: dict[str, int] = {}
        toc_levels: dict[str, int] = {}
        for style in root.findall("w:style", namespaces=NAMESPACES):
            style_id = style.get(f"{{{WORD_NAMESPACE}}}styleId")
            if not style_id:
                continue
            name = style.find("w:name", namespaces=NAMESPACES)
            style_name = (
                name.get(f"{{{WORD_NAMESPACE}}}val", "")
                if name is not None
                else ""
            )
            if self._is_toc_style_name(style_id) or self._is_toc_style_name(
                style_name
            ):
                toc_levels[style_id] = self._toc_style_level(
                    style_id,
                    style_name,
                )
            outline_level = self._outline_level_value(
                style.find("w:pPr/w:outlineLvl", namespaces=NAMESPACES)
            )
            if outline_level is not None:
                levels[style_id] = outline_level
                continue
            match = HEADING_STYLE_PATTERN.search(f"{style_id} {style_name}")
            if match is not None:
                levels[style_id] = int(match.group(1))
        return DocxStyleCatalog(
            heading_levels=levels,
            toc_levels=toc_levels,
        )

    def _iter_body_elements(self, body: etree._Element):
        for child in body:
            if child.tag == f"{{{WORD_NAMESPACE}}}p" or child.tag == f"{{{WORD_NAMESPACE}}}tbl":
                yield child
            elif child.tag == f"{{{WORD_NAMESPACE}}}sdt":
                content = child.find("w:sdtContent", namespaces=NAMESPACES)
                if content is not None:
                    yield from self._iter_body_elements(content)

    def _to_document_block(
        self,
        element: etree._Element,
        style_catalog: DocxStyleCatalog,
        block_index: int,
    ) -> DocumentBlock | None:
        source = self._source_for_element(element)
        if element.tag == f"{{{WORD_NAMESPACE}}}tbl":
            text = self._table_text(element)
            return DocumentBlock(
                id=self._block_id(block_index),
                type=DocumentBlockType.TABLE,
                text=text,
                table_layout=self._table_layout(element),
                source=source,
            )

        text = self._visible_text(element)
        if not text:
            return None
        style_id = self._paragraph_style_id(element)
        target_bookmark = self._target_bookmark(element)
        if self._is_toc_paragraph(
            element,
            style_id,
            frozenset(style_catalog.toc_levels),
        ):
            return DocumentBlock(
                id=self._block_id(block_index),
                type=DocumentBlockType.INDEX,
                text=text,
                level=style_catalog.toc_levels.get(style_id or ""),
                target_bookmark=target_bookmark,
                source=source,
            )
        level = self._direct_outline_level(element) or style_catalog.heading_levels.get(
            style_id or ""
        )
        if level is not None:
            return DocumentBlock(
                id=self._block_id(block_index),
                type=DocumentBlockType.TITLE,
                text=text,
                level=level,
                source=source,
            )
        if self._paragraph_is_list(element):
            return DocumentBlock(
                id=self._block_id(block_index),
                type=DocumentBlockType.LIST,
                text=text,
                source=source,
            )
        fallback_heading_level = self._fallback_heading_level(element, text)
        if fallback_heading_level is not None:
            return DocumentBlock(
                id=self._block_id(block_index),
                type=DocumentBlockType.TITLE,
                text=text,
                level=fallback_heading_level,
                source=source,
            )
        return DocumentBlock(
            id=self._block_id(block_index),
            type=DocumentBlockType.TEXT,
            text=text,
            source=source,
        )

    def _static_toc_blocks(
        self,
        element: etree._Element,
        first_block_index: int,
    ) -> tuple[DocumentBlock, ...]:
        """在已确认的静态目录区域中，将段落或表格行转换为独立目录块。"""
        if element.tag == f"{{{WORD_NAMESPACE}}}p":
            heading = self._static_toc_heading(self._visible_text(element))
            if heading is None:
                return ()
            return (
                DocumentBlock(
                    id=self._block_id(first_block_index),
                    type=DocumentBlockType.INDEX,
                    text=heading,
                    level=self._static_heading_level(heading),
                    source=self._source_for_element(element),
                ),
            )
        if element.tag != f"{{{WORD_NAMESPACE}}}tbl":
            return ()

        blocks: list[DocumentBlock] = []
        for row in element.findall("./w:tr", namespaces=NAMESPACES):
            row_text = " ".join(
                text
                for cell in row.findall("./w:tc", namespaces=NAMESPACES)
                if (text := self._visible_text(cell))
            )
            heading = self._static_toc_heading(row_text)
            if heading is None:
                continue
            blocks.append(
                DocumentBlock(
                    id=self._block_id(first_block_index + len(blocks)),
                    type=DocumentBlockType.INDEX,
                    text=heading,
                    level=self._static_heading_level(heading),
                    source=self._source_for_element(row),
                )
            )
        return tuple(blocks)

    @staticmethod
    def _static_toc_heading(text: str) -> str | None:
        match = STATIC_TOC_ENTRY_PATTERN.fullmatch(text)
        if match is None:
            return None
        heading = STATIC_TOC_WHITESPACE_PATTERN.sub(
            " ",
            match.group("heading"),
        ).strip()
        return heading or None

    @staticmethod
    def _is_static_toc_marker(element: etree._Element) -> bool:
        if element.tag != f"{{{WORD_NAMESPACE}}}p":
            return False
        return STATIC_TOC_MARKER_PATTERN.fullmatch(
            DocxOOXMLExtractor._visible_text(element)
        ) is not None

    @staticmethod
    def _source_for_element(element: etree._Element) -> DocumentBlockSource:
        return DocumentBlockSource(
            artifact=DOCUMENT_XML_MEMBER,
            locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
            source_pointer=DocxOOXMLExtractor._ooxml_path(element),
            bookmark_names=tuple(
                bookmark.get(f"{{{WORD_NAMESPACE}}}name")
                for bookmark in element.findall(
                    ".//w:bookmarkStart",
                    namespaces=NAMESPACES,
                )
                if bookmark.get(f"{{{WORD_NAMESPACE}}}name")
            ),
        )

    @classmethod
    def _promote_static_toc_targets(
        cls,
        blocks: list[DocumentBlock],
    ) -> list[DocumentBlock]:
        """用静态目录提供的结构证据提升无样式正文标题，且只接受唯一匹配。"""
        promoted = list(blocks)
        for index_position, index_block in enumerate(blocks):
            if (
                index_block.type is not DocumentBlockType.INDEX
                or index_block.target_bookmark is not None
            ):
                continue
            target = cls._unique_static_toc_target(
                index_block.text,
                promoted[index_position + 1 :],
            )
            if target is None or target.type is DocumentBlockType.TITLE:
                continue
            target_position = next(
                position
                for position, block in enumerate(promoted)
                if block.id == target.id
            )
            level = (
                cls._static_heading_level(target.text)
                or cls._static_heading_level(index_block.text)
                or 1
            )
            promoted[target_position] = target.model_copy(
                update={"type": DocumentBlockType.TITLE, "level": level}
            )
        return promoted

    @classmethod
    def _unique_static_toc_target(
        cls,
        index_text: str,
        candidate_blocks: list[DocumentBlock],
    ) -> DocumentBlock | None:
        candidates = [
            block
            for block in candidate_blocks
            if block.type
            in {
                DocumentBlockType.TITLE,
                DocumentBlockType.TEXT,
                DocumentBlockType.LIST,
            }
        ]
        index_identity = cls._static_heading_identity(index_text)
        exact_matches = [
            block
            for block in candidates
            if cls._static_heading_identity(block.text) == index_identity
        ]
        if len(exact_matches) == 1:
            return exact_matches[0]
        if exact_matches:
            return None

        prefix_matches = [
            block
            for block in candidates
            if len(index_identity) >= MIN_STATIC_HEADING_IDENTITY_CHARACTERS
            and cls._static_heading_identity(block.text).startswith(index_identity)
        ]
        if len(prefix_matches) == 1:
            return prefix_matches[0]
        if prefix_matches:
            return None

        index_without_number = cls._static_heading_identity(
            index_text,
            strip_number=True,
        )
        if len(index_without_number) < MIN_STATIC_HEADING_IDENTITY_CHARACTERS:
            return None
        number_agnostic_matches = [
            block
            for block in candidates
            if cls._static_heading_identity(block.text, strip_number=True)
            == index_without_number
        ]
        return (
            number_agnostic_matches[0]
            if len(number_agnostic_matches) == 1
            else None
        )

    @staticmethod
    def _static_heading_identity(
        text: str,
        *,
        strip_number: bool = False,
    ) -> str:
        normalized = unicodedata.normalize("NFKC", text).casefold()
        collapsed = STATIC_TOC_WHITESPACE_PATTERN.sub("", normalized)
        number_match = STATIC_HEADING_NUMBER_PATTERN.match(collapsed)
        if number_match is None:
            return collapsed
        remainder = collapsed[number_match.end() :]
        if strip_number:
            return remainder
        numbering = number_match.group("numbering").replace(".", "")
        return f"{numbering}{remainder}"

    @staticmethod
    def _static_heading_level(text: str) -> int | None:
        normalized = unicodedata.normalize("NFKC", text).strip()
        match = STATIC_HEADING_NUMBER_PATTERN.match(normalized)
        if match is None:
            return None
        return min(match.group("numbering").count(".") + 1, MAX_HEADING_LEVEL)

    @staticmethod
    def _block_id(block_index: int) -> str:
        return f"docx-b{block_index + 1:06d}"

    @staticmethod
    def _paragraph_style_id(element: etree._Element) -> str | None:
        style = element.find("w:pPr/w:pStyle", namespaces=NAMESPACES)
        return style.get(f"{{{WORD_NAMESPACE}}}val") if style is not None else None

    @staticmethod
    def _target_bookmark(element: etree._Element) -> str | None:
        hyperlink = element.find(".//w:hyperlink", namespaces=NAMESPACES)
        if hyperlink is None:
            return None
        return hyperlink.get(f"{{{WORD_NAMESPACE}}}anchor")

    @staticmethod
    def _is_toc_style_name(value: str) -> bool:
        normalized = STATIC_TOC_WHITESPACE_PATTERN.sub("", value).casefold()
        return TOC_STYLE_NAME_PATTERN.fullmatch(normalized) is not None

    @staticmethod
    def _toc_style_level(style_id: str, style_name: str) -> int:
        """从 TOC/目录样式末尾数字读取一基目录层级，无数字时按一级。"""
        for value in (style_name, style_id):
            normalized = STATIC_TOC_WHITESPACE_PATTERN.sub("", value).casefold()
            digits = "".join(character for character in normalized if character.isdigit())
            if digits:
                return min(max(int(digits), 1), MAX_HEADING_LEVEL)
        return 1

    @staticmethod
    def _is_toc_paragraph(
        element: etree._Element,
        style_id: str | None,
        toc_style_ids: frozenset[str],
    ) -> bool:
        normalized_style = (style_id or "").replace(" ", "").casefold()
        if (
            normalized_style.startswith(TOC_STYLE_PREFIX)
            or style_id in toc_style_ids
        ):
            return True
        field_values = element.xpath(
            ".//w:instrText/text() | .//w:fldSimple/@w:instr",
            namespaces=NAMESPACES,
        )
        return any(TOC_FIELD_MARKER in str(value).casefold() for value in field_values)

    @staticmethod
    def _paragraph_is_list(element: etree._Element) -> bool:
        return element.find("w:pPr/w:numPr", namespaces=NAMESPACES) is not None

    @staticmethod
    def _outline_level_value(element: etree._Element | None) -> int | None:
        """将 OOXML 的零基大纲级别转换成业务使用的一基标题级别。"""
        if element is None:
            return None
        value = element.get(f"{{{WORD_NAMESPACE}}}val")
        if value is None or not value.isdigit():
            return None
        outline_level = int(value)
        if not 0 <= outline_level < MAX_HEADING_LEVEL:
            return None
        return outline_level + OOXML_OUTLINE_LEVEL_OFFSET

    @classmethod
    def _direct_outline_level(cls, element: etree._Element) -> int | None:
        return cls._outline_level_value(
            element.find("w:pPr/w:outlineLvl", namespaces=NAMESPACES)
        )

    @staticmethod
    def _fallback_heading_level(
        element: etree._Element,
        text: str,
    ) -> int | None:
        """无语义样式的文档仅接受短的、非编号列表的章节编号，避免把正文当标题。"""
        if (
            len(text) > MAX_FALLBACK_HEADING_CHARACTERS
            or DocxOOXMLExtractor._paragraph_is_list(element)
        ):
            return None
        decimal_match = DECIMAL_HEADING_PATTERN.match(text)
        if decimal_match is not None:
            component_count = len(
                re.findall(r"\d+", decimal_match.group("numbering"))
            )
            return min(component_count, MAX_HEADING_LEVEL)
        if CHINESE_CHAPTER_HEADING_PATTERN.match(text) is not None:
            return 1
        if CHINESE_ENUMERATED_HEADING_PATTERN.match(text) is not None:
            return 1
        if PARENTHESIZED_HEADING_PATTERN.match(text) is not None:
            return 1
        return None

    @staticmethod
    def _raw_visible_text(element: etree._Element) -> str:
        text_nodes = element.xpath(
            ".//w:t[not(ancestor::w:del)]/text()",
            namespaces=NAMESPACES,
        )
        return "".join(str(value) for value in text_nodes)

    @staticmethod
    def _visible_text(element: etree._Element) -> str:
        return DocxOOXMLExtractor._raw_visible_text(element).strip()

    def _table_text(self, table: etree._Element) -> str:
        """把 OOXML 合并单元格展开为无歧义、矩形友好的管道表文本。

        `w:gridSpan` 表示一个物理单元格占用多个逻辑列，`w:vMerge` 的续接单元格
        通常没有可见文字。若直接拼接物理 `w:tc`，表头三列、备注行两枚物理单元格
        会变成不等宽表格。这里在仍掌握 OOXML 结构时展开逻辑值；显式外框用于区分
        Markdown 边框和真实的空首/尾单元格。
        """
        rows: list[str] = []
        active_vertical_merges: dict[int, str] = {}
        for row in table.findall("./w:tr", namespaces=NAMESPACES):
            cells = self._logical_table_row(row, active_vertical_merges)
            if any(cells):
                rows.append(
                    f"{TABLE_ROW_BORDER} "
                    f"{TABLE_CELL_SEPARATOR.join(cells)} "
                    f"{TABLE_ROW_BORDER}"
                )
        return LIST_SEPARATOR.join(rows)

    @staticmethod
    def _table_layout(table: etree._Element) -> TableLayoutKind:
        """只在原始单元格可无损映射为矩形文本网格时标记为简单表格。"""
        row_widths: set[int] = set()
        header_rows = 0
        for row in table.findall("./w:tr", namespaces=NAMESPACES):
            if row.find("./w:trPr/w:tblHeader", namespaces=NAMESPACES) is not None:
                header_rows += 1
            row_width = 0
            for cell in row.findall("./w:tc", namespaces=NAMESPACES):
                if DocxOOXMLExtractor._table_cell_grid_span(cell) > DEFAULT_TABLE_GRID_SPAN:
                    return TableLayoutKind.COMPLEX
                if cell.find("./w:tcPr/w:vMerge", namespaces=NAMESPACES) is not None:
                    return TableLayoutKind.COMPLEX
                if any(
                    cell.find(f".//w:{element_name}", namespaces=NAMESPACES) is not None
                    for element_name in ("tbl", "drawing", "pict", "object", "txbxContent")
                ):
                    return TableLayoutKind.COMPLEX
                if TABLE_ROW_BORDER in DocxOOXMLExtractor._visible_text(cell):
                    return TableLayoutKind.COMPLEX
                if LIST_SEPARATOR in DocxOOXMLExtractor._visible_text(cell):
                    return TableLayoutKind.COMPLEX
                row_width += DEFAULT_TABLE_GRID_SPAN
            row_width += DocxOOXMLExtractor._table_grid_edge_width(row, "gridBefore")
            row_width += DocxOOXMLExtractor._table_grid_edge_width(row, "gridAfter")
            row_widths.add(row_width)
        if len(row_widths) > 1 or header_rows > 1:
            return TableLayoutKind.COMPLEX
        return TableLayoutKind.SIMPLE

    def _logical_table_row(
        self,
        row: etree._Element,
        active_vertical_merges: dict[int, str],
    ) -> tuple[str, ...]:
        """按 OOXML 网格列展开一行，并维护仅对相邻后续行有效的纵向合并。"""
        leading_empty_cells = self._table_grid_edge_width(row, "gridBefore")
        trailing_empty_cells = self._table_grid_edge_width(row, "gridAfter")
        logical_cells: list[str] = [""] * leading_empty_cells
        column_index = leading_empty_cells
        active_before_row = set(active_vertical_merges)
        covered_columns: set[int] = set()

        for cell in row.findall("./w:tc", namespaces=NAMESPACES):
            grid_span = self._table_cell_grid_span(cell)
            covered = tuple(
                range(column_index, column_index + grid_span)
            )
            covered_columns.update(covered)
            text = self._visible_text(cell)
            vertical_merge = cell.find("./w:tcPr/w:vMerge", namespaces=NAMESPACES)

            if vertical_merge is None:
                # 普通单元格明确终止此前占用相同逻辑列的纵向合并。
                logical_cells.extend(text for _ in covered)
                for covered_column in covered:
                    active_vertical_merges.pop(covered_column, None)
            else:
                merge_value = vertical_merge.get(f"{{{WORD_NAMESPACE}}}val")
                if merge_value == VERTICAL_MERGE_RESTART:
                    logical_cells.extend(text for _ in covered)
                    for covered_column in covered:
                        active_vertical_merges[covered_column] = text
                else:
                    # 缺少 val 与显式 continue 都是续接；每个逻辑列从紧邻的起始
                    # 单元格继承原文。缺失起始证据时保留当前原文或空值，不猜内容。
                    logical_cells.extend(
                        active_vertical_merges.get(covered_column, text)
                        for covered_column in covered
                    )
            column_index += grid_span

        logical_cells.extend("" for _ in range(trailing_empty_cells))
        # 纵向合并必须逐行连续。上一行存在但本行没有对应逻辑单元格时立即终止，
        # 防止继承值越过不相关行泄漏到后续表格内容。
        for stale_column in active_before_row - covered_columns:
            active_vertical_merges.pop(stale_column, None)
        return tuple(logical_cells)

    @staticmethod
    def _table_cell_grid_span(cell: etree._Element) -> int:
        grid_span = cell.find("./w:tcPr/w:gridSpan", namespaces=NAMESPACES)
        if grid_span is None:
            return DEFAULT_TABLE_GRID_SPAN
        value = grid_span.get(f"{{{WORD_NAMESPACE}}}val")
        if value is None or not value.isdigit():
            return DEFAULT_TABLE_GRID_SPAN
        return max(int(value), DEFAULT_TABLE_GRID_SPAN)

    @staticmethod
    def _table_grid_edge_width(row: etree._Element, property_name: str) -> int:
        edge = row.find(f"./w:trPr/w:{property_name}", namespaces=NAMESPACES)
        if edge is None:
            return EMPTY_TABLE_GRID_EDGE
        value = edge.get(f"{{{WORD_NAMESPACE}}}val")
        if value is None or not value.isdigit():
            return EMPTY_TABLE_GRID_EDGE
        return max(int(value), EMPTY_TABLE_GRID_EDGE)

    @staticmethod
    def _ooxml_path(element: etree._Element) -> str:
        components: list[str] = []
        current: etree._Element | None = element
        while current is not None:
            local_name = etree.QName(current).localname
            previous_same = sum(
                1
                for sibling in current.itersiblings(preceding=True)
                if sibling.tag == current.tag
            )
            components.append(f"w:{local_name}[{previous_same + 1}]")
            current = current.getparent()
        return "/" + "/".join(reversed(components))
