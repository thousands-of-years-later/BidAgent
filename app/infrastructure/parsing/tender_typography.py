from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass

from lxml import etree

from app.application.ports.tender_typography import TenderTypographyResult
from app.business.bid_parsing.tender_device_library import TenderBoldLine
from app.domain.document_ir import DocumentIR
from app.domain.ori_document import DocumentFormat
from app.infrastructure.parsing.docx_ooxml_extractor import (
    DOCUMENT_XML_MEMBER,
    NAMESPACES,
    STYLES_XML_MEMBER,
    WORD_NAMESPACE,
)


OOXML_FALSE_VALUES = frozenset({"0", "false", "off", "no"})
DOCX_BOLD_LINE_MAPPING_AMBIGUOUS = "DOCX_BOLD_LINE_MAPPING_AMBIGUOUS"


@dataclass(frozen=True, slots=True)
class _StyleInfo:
    based_on: str | None
    bold: bool | None


class DocxTenderTypographyExtractor:
    """从 DOCX OOXML 计算每个可见逻辑行的有效粗体格式。"""

    def extract(
        self,
        stream: io.BufferedIOBase | io.BytesIO,
        document: DocumentIR,
    ) -> TenderTypographyResult:
        stream.seek(0)
        source = stream.read()
        if not isinstance(source, bytes) or not zipfile.is_zipfile(io.BytesIO(source)):
            raise ValueError("DOCX typography source must be a ZIP archive")
        with zipfile.ZipFile(io.BytesIO(source)) as archive:
            root = self._parse_xml(archive.read(DOCUMENT_XML_MEMBER))
            styles_root = (
                self._parse_xml(archive.read(STYLES_XML_MEMBER))
                if STYLES_XML_MEMBER in archive.namelist()
                else None
            )

        styles, default_bold = self._styles(styles_root)
        blocks_by_pointer = {
            block.source.source_pointer: block
            for page in document.pages
            for block in page.blocks
        }
        bold_lines: list[TenderBoldLine] = []
        review_issue_codes: list[str] = []
        for paragraph in root.xpath(".//w:body//w:p", namespaces=NAMESPACES):
            pointer = self._ooxml_path(paragraph)
            block = blocks_by_pointer.get(pointer)
            if block is None:
                continue
            paragraph_style = self._style_id(paragraph, "w:pPr/w:pStyle")
            paragraph_bold = self._resolve_style_bold(
                paragraph_style, styles, default_bold
            )
            lines = self._paragraph_lines(
                paragraph,
                styles=styles,
                paragraph_bold=paragraph_bold,
            )
            block_lines = [line.strip() for line in block.text.splitlines()]
            for extracted_index, (text, flags) in enumerate(lines):
                if not text or not flags or not all(flags):
                    continue
                matching_indexes = [
                    index for index, block_text in enumerate(block_lines) if block_text == text
                ]
                if len(matching_indexes) != 1:
                    # 当前统一 DocumentIR 必须能唯一定位粗体行，不能只凭相似文本猜测。
                    review_issue_codes.append(DOCX_BOLD_LINE_MAPPING_AMBIGUOUS)
                    continue
                bold_lines.append(
                    TenderBoldLine(
                        block_id=block.id,
                        line_index=matching_indexes[0],
                        text=text,
                    )
                )
        return TenderTypographyResult(
            bold_lines=tuple(bold_lines),
            review_issue_codes=tuple(dict.fromkeys(review_issue_codes)),
        )

    def _paragraph_lines(
        self,
        paragraph: etree._Element,
        *,
        styles: dict[str, _StyleInfo],
        paragraph_bold: bool,
    ) -> list[tuple[str, list[bool]]]:
        lines: list[tuple[str, list[bool]]] = []
        parts: list[str] = []
        bold_flags: list[bool] = []

        def flush() -> None:
            text = "".join(parts).strip()
            if text:
                lines.append((text, list(bold_flags)))
            parts.clear()
            bold_flags.clear()

        for run in paragraph.xpath(".//w:r[not(ancestor::w:del)]", namespaces=NAMESPACES):
            if self._on_off(run.find("w:rPr/w:vanish", namespaces=NAMESPACES)) is True:
                continue
            direct = self._bold_property(run.find("w:rPr", namespaces=NAMESPACES))
            run_style = self._style_id(run, "w:rPr/w:rStyle")
            effective_bold = (
                direct
                if direct is not None
                else self._resolve_style_bold(
                    run_style,
                    styles,
                    paragraph_bold,
                )
            )
            for node in run.iter():
                local_name = etree.QName(node).localname
                if local_name == "t" and node.text:
                    parts.append(node.text)
                    if node.text.strip():
                        bold_flags.append(effective_bold)
                elif local_name == "tab":
                    parts.append("\t")
                elif local_name in {"br", "cr"}:
                    flush()
        flush()
        return lines

    @classmethod
    def _styles(
        cls,
        root: etree._Element | None,
    ) -> tuple[dict[str, _StyleInfo], bool]:
        if root is None:
            return {}, False
        default = cls._bold_property(
            root.find("w:docDefaults/w:rPrDefault/w:rPr", namespaces=NAMESPACES)
        )
        result: dict[str, _StyleInfo] = {}
        for style in root.findall("w:style", namespaces=NAMESPACES):
            style_id = style.get(f"{{{WORD_NAMESPACE}}}styleId")
            if not style_id:
                continue
            based_on = style.find("w:basedOn", namespaces=NAMESPACES)
            result[style_id] = _StyleInfo(
                based_on=(
                    based_on.get(f"{{{WORD_NAMESPACE}}}val")
                    if based_on is not None
                    else None
                ),
                bold=cls._bold_property(style.find("w:rPr", namespaces=NAMESPACES)),
            )
        return result, bool(default)

    @classmethod
    def _resolve_style_bold(
        cls,
        style_id: str | None,
        styles: dict[str, _StyleInfo],
        default: bool,
    ) -> bool:
        seen: set[str] = set()
        current = style_id
        while current and current not in seen:
            seen.add(current)
            style = styles.get(current)
            if style is None:
                break
            if style.bold is not None:
                return style.bold
            current = style.based_on
        return default

    @classmethod
    def _bold_property(cls, properties: etree._Element | None) -> bool | None:
        if properties is None:
            return None
        western = cls._on_off(properties.find("w:b", namespaces=NAMESPACES))
        complex_script = cls._on_off(properties.find("w:bCs", namespaces=NAMESPACES))
        return western if western is not None else complex_script

    @staticmethod
    def _on_off(element: etree._Element | None) -> bool | None:
        if element is None:
            return None
        value = element.get(f"{{{WORD_NAMESPACE}}}val")
        return value is None or value.casefold() not in OOXML_FALSE_VALUES

    @staticmethod
    def _style_id(element: etree._Element, path: str) -> str | None:
        style = element.find(path, namespaces=NAMESPACES)
        return style.get(f"{{{WORD_NAMESPACE}}}val") if style is not None else None

    @staticmethod
    def _parse_xml(content: bytes) -> etree._Element:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        return etree.fromstring(content, parser=parser)

    @staticmethod
    def _ooxml_path(element: etree._Element) -> str:
        components: list[str] = []
        current: etree._Element | None = element
        while current is not None:
            previous_same = sum(
                1
                for sibling in current.itersiblings(preceding=True)
                if sibling.tag == current.tag
            )
            components.append(f"w:{etree.QName(current).localname}[{previous_same + 1}]")
            current = current.getparent()
        return "/" + "/".join(reversed(components))


class FormatRoutingTenderTypographyExtractor:
    """PDF 按已确认规则不判断粗体，DOCX 才读取 OOXML 字体证据。"""

    def __init__(self, docx_extractor: DocxTenderTypographyExtractor | None = None) -> None:
        self._docx_extractor = docx_extractor or DocxTenderTypographyExtractor()

    def extract(
        self,
        stream: io.BufferedIOBase | io.BytesIO,
        document: DocumentIR,
        file_format: DocumentFormat,
    ) -> TenderTypographyResult:
        if file_format is DocumentFormat.PDF:
            return TenderTypographyResult()
        if file_format is DocumentFormat.DOCX:
            return self._docx_extractor.extract(stream, document)
        raise ValueError("unsupported tender document format")
