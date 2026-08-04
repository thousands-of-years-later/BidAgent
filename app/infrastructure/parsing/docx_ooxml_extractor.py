from __future__ import annotations

import io
import re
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
)
from app.shared.constants import (
    DEFAULT_DOCX_MAX_ARCHIVE_MEMBERS,
    DEFAULT_DOCX_MAX_UNCOMPRESSED_BYTES,
    DOCX_REQUIRED_ARCHIVE_MEMBERS,
)


WORD_NAMESPACE: Final = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NAMESPACES: Final = {"w": WORD_NAMESPACE}
DOCUMENT_XML_MEMBER: Final = "word/document.xml"
STYLES_XML_MEMBER: Final = "word/styles.xml"
RELATIONSHIP_SUFFIX: Final = ".rels"
XML_SUFFIX: Final = ".xml"
DOCTYPE_MARKER: Final = b"<!DOCTYPE"
HEADING_STYLE_PATTERN: Final = re.compile(r"(?:heading|标题)\s*([1-9])", re.IGNORECASE)
TOC_STYLE_PREFIX: Final = "toc"
TOC_FIELD_MARKER: Final = "toc"
LIST_SEPARATOR: Final = "\n"
TABLE_CELL_SEPARATOR: Final = " | "
OOXML_OUTLINE_LEVEL_OFFSET: Final = 1
MAX_HEADING_LEVEL: Final = 9
MAX_FALLBACK_HEADING_CHARACTERS: Final = 60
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


@dataclass(frozen=True, slots=True)
class DocxExtractionResult:
    """DOCX 正文中按 XML 文档顺序排列的可追溯内容块。"""

    blocks: tuple[DocumentBlock, ...]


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
        stream.seek(0)
        source = stream.read()
        if not isinstance(source, bytes) or not source:
            raise ValueError("DOCX source must not be empty")
        self._validate_archive(source)

        # python-docx 提供包级兼容性校验；具体顺序和目录锚点由 OOXML 保留。
        PythonDocxDocument(io.BytesIO(source))
        with zipfile.ZipFile(io.BytesIO(source)) as archive:
            body_root = self._parse_xml(archive.read(DOCUMENT_XML_MEMBER))
            style_levels = self._read_style_levels(archive)

        body = body_root.find("w:body", namespaces=NAMESPACES)
        if body is None:
            raise ValueError("DOCX document XML must contain a body")

        blocks: list[DocumentBlock] = []
        for element in self._iter_body_elements(body):
            block = self._to_document_block(element, style_levels, len(blocks))
            if block is not None:
                blocks.append(block)
        if not blocks:
            raise ValueError("DOCX body does not contain usable content")
        return DocxExtractionResult(blocks=tuple(blocks))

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

    def _read_style_levels(
        self,
        archive: zipfile.ZipFile,
    ) -> dict[str, int]:
        if STYLES_XML_MEMBER not in archive.namelist():
            return {}
        root = self._parse_xml(archive.read(STYLES_XML_MEMBER))
        levels: dict[str, int] = {}
        for style in root.findall("w:style", namespaces=NAMESPACES):
            style_id = style.get(f"{{{WORD_NAMESPACE}}}styleId")
            if not style_id:
                continue
            outline_level = self._outline_level_value(
                style.find("w:pPr/w:outlineLvl", namespaces=NAMESPACES)
            )
            if outline_level is not None:
                levels[style_id] = outline_level
                continue
            name = style.find("w:name", namespaces=NAMESPACES)
            style_name = name.get(f"{{{WORD_NAMESPACE}}}val", "") if name is not None else ""
            match = HEADING_STYLE_PATTERN.search(f"{style_id} {style_name}")
            if match is not None:
                levels[style_id] = int(match.group(1))
        return levels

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
        style_levels: dict[str, int],
        block_index: int,
    ) -> DocumentBlock | None:
        source = DocumentBlockSource(
            artifact=DOCUMENT_XML_MEMBER,
            locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
            source_pointer=self._ooxml_path(element),
            bookmark_names=tuple(
                bookmark.get(f"{{{WORD_NAMESPACE}}}name")
                for bookmark in element.findall(".//w:bookmarkStart", namespaces=NAMESPACES)
                if bookmark.get(f"{{{WORD_NAMESPACE}}}name")
            ),
        )
        if element.tag == f"{{{WORD_NAMESPACE}}}tbl":
            text = self._table_text(element)
            if not text:
                return None
            return DocumentBlock(
                id=self._block_id(block_index),
                type=DocumentBlockType.TABLE,
                text=text,
                source=source,
            )

        text = self._visible_text(element)
        if not text:
            return None
        style_id = self._paragraph_style_id(element)
        target_bookmark = self._target_bookmark(element)
        if self._is_toc_paragraph(element, style_id):
            return DocumentBlock(
                id=self._block_id(block_index),
                type=DocumentBlockType.INDEX,
                text=text,
                target_bookmark=target_bookmark,
                source=source,
            )
        level = self._direct_outline_level(element) or style_levels.get(style_id or "")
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
    def _is_toc_paragraph(element: etree._Element, style_id: str | None) -> bool:
        normalized_style = (style_id or "").replace(" ", "").casefold()
        if normalized_style.startswith(TOC_STYLE_PREFIX):
            return True
        field_values = element.xpath(".//w:instrText/text() | .//w:fldSimple/@w:instr", namespaces=NAMESPACES)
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
    def _visible_text(element: etree._Element) -> str:
        text_nodes = element.xpath(
            ".//w:t[not(ancestor::w:del)]/text()",
            namespaces=NAMESPACES,
        )
        return "".join(str(value) for value in text_nodes).strip()

    def _table_text(self, table: etree._Element) -> str:
        rows: list[str] = []
        for row in table.findall("./w:tr", namespaces=NAMESPACES):
            cells = [
                self._visible_text(cell)
                for cell in row.findall("./w:tc", namespaces=NAMESPACES)
            ]
            if any(cells):
                rows.append(TABLE_CELL_SEPARATOR.join(cells))
        return LIST_SEPARATOR.join(rows)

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
