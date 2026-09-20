from __future__ import annotations

import io
import re
import zipfile
from copy import deepcopy
from dataclasses import dataclass

from lxml import etree

from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockType,
    DocumentSourceLocatorKind,
)
from app.infrastructure.parsing.docx_ooxml_extractor import (
    DOCUMENT_XML_MEMBER,
    NAMESPACES,
    WORD_NAMESPACE,
    DocxOOXMLExtractor,
)


# 解析器产生的路径只包含带序号的 OOXML 元素；限制语法可阻止任意 XPath 表达式。
OOXML_TABLE_PATH_PATTERN = re.compile(
    r"^/w:[A-Za-z][A-Za-z0-9]*\[[1-9][0-9]*\]"
    r"(?:/w:[A-Za-z][A-Za-z0-9]*\[[1-9][0-9]*\])*$"
)
HEADER_FOOTER_REFERENCE_NAMES = frozenset({"headerReference", "footerReference"})


@dataclass(frozen=True, slots=True)
class LocatedDocxTable:
    """原文中的唯一表格节点，路径和文字均与 DocumentIR 对齐。"""

    source_pointer: str
    text: str
    element: etree._Element


class DocxTableLocator:
    """通过 DocumentIR 的 OOXML 路径在原始 DOCX 中精确定位表格。"""

    def locate(self, source: bytes, block: DocumentBlock) -> LocatedDocxTable:
        if block.type is not DocumentBlockType.TABLE:
            raise ValueError("table location requires a TABLE block")
        locator = block.source
        if (
            locator.artifact != DOCUMENT_XML_MEMBER
            or locator.locator_kind is not DocumentSourceLocatorKind.OOXML_PATH
            or OOXML_TABLE_PATH_PATTERN.fullmatch(locator.source_pointer) is None
        ):
            raise ValueError("table location is not a valid OOXML table path")

        # 复用已有的归档成员、解压大小、DOCTYPE 与 python-docx 校验边界。
        extracted = DocxOOXMLExtractor().extract(io.BytesIO(source))
        matches = tuple(
            candidate
            for candidate in extracted.blocks
            if candidate.type is DocumentBlockType.TABLE
            and candidate.source.source_pointer == locator.source_pointer
        )
        if len(matches) != 1:
            raise ValueError("table location does not identify one source table")
        if matches[0].text != block.text:
            raise ValueError("table content differs from the stored document block")

        with zipfile.ZipFile(io.BytesIO(source)) as archive:
            document_xml = archive.read(DOCUMENT_XML_MEMBER)
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        root = etree.fromstring(document_xml, parser=parser)
        nodes = root.xpath(locator.source_pointer, namespaces=NAMESPACES)
        if len(nodes) != 1 or nodes[0].tag != f"{{{WORD_NAMESPACE}}}tbl":
            raise ValueError("table location does not identify one source table")
        return LocatedDocxTable(
            source_pointer=locator.source_pointer,
            text=matches[0].text,
            element=nodes[0],
        )


class DocxTableIsolator:
    """生成正文仅含目标原始表格的新 DOCX，保留其原包资源依赖。"""

    def __init__(self, locator: DocxTableLocator | None = None) -> None:
        self._locator = locator or DocxTableLocator()

    def isolate(self, source: bytes, block: DocumentBlock) -> bytes:
        located = self._locator.locate(source, block)
        root = located.element.getroottree().getroot()
        body = root.find("w:body", namespaces=NAMESPACES)
        if body is None:
            raise ValueError("DOCX document body is missing")
        section_properties = body.find("w:sectPr", namespaces=NAMESPACES)
        for child in tuple(body):
            if child is not section_properties:
                body.remove(child)
        # 目标表可能原本被内容控件包裹；直接复制 w:tbl 后，新正文只有该表。
        body.insert(0, deepcopy(located.element))
        if section_properties is not None:
            # 页眉页脚属于原文其他内容；保留原页尺寸和边距，但不渲染这些内容。
            for child in tuple(section_properties):
                if etree.QName(child).localname in HEADER_FOOTER_REFERENCE_NAMES:
                    section_properties.remove(child)
        isolated_xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8")

        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(source)) as original:
            with zipfile.ZipFile(output, mode="w") as destination:
                for member in original.infolist():
                    content = (
                        isolated_xml
                        if member.filename == DOCUMENT_XML_MEMBER
                        else original.read(member.filename)
                    )
                    destination.writestr(member, content)
        return output.getvalue()
