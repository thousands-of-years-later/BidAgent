from __future__ import annotations

import html as html_module
import re
import unicodedata
from dataclasses import dataclass, replace
from enum import StrEnum

from lxml import etree, html

from app.domain.bid_device_library import TenderSourceReference
from app.domain.bid_document_section import TenderTopLevelSection
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockType,
    DocumentIR,
    DocumentPaginationKind,
    TableLayoutKind,
)
from app.domain.ori_document import DocumentFormat


SEMANTIC_HEADING_PATTERN = re.compile(
    r"第\s*[零〇一二三四五六七八九十百千万两\d]+\s*(?P<unit>编|篇|卷|部分|章|节)"
)
# PDF table_caption 只有在整段文本本身就是一个完整语义标题时才允许作为章节边界。
# 该模式刻意锚定首尾，阻止“参数详见第四章”等包含式引用冒充正文起点或结尾。
STRICT_SEMANTIC_HEADING_PATTERN = re.compile(
    r"^\s*(?P<identifier>第\s*[零〇一二三四五六七八九十百千万两\d]+\s*"
    r"(?P<unit>编|篇|卷|部分|章|节))"
    r"(?:\s*[:：、.．-]?\s*)(?P<title>\S.*)\s*$"
)
NUMERIC_HEADING_PATTERN = re.compile(r"^\s*(?P<number>\d+(?:[.．]\d+)*)")
CHINESE_ENUM_HEADING_PATTERN = re.compile(r"^\s*[一二三四五六七八九十百]+[、.．]")
ROMAN_HEADING_PATTERN = re.compile(r"^\s*[IVXLCDM]+[、.．]?\s", re.IGNORECASE)
ANNEX_KEYWORD = "附表"
ANNEX_TABLE_HEADING_PATTERN = re.compile(r"^\s*附表")
DEFAULT_HEADING_LEVEL = 1
PIPE_SEPARATOR_PATTERN = re.compile(r"^:?-{3,}:?$")
UNESCAPED_PIPE_PATTERN = re.compile(r"(?<!\\)\|")
PDF_VISUAL_SPAN_PATTERN = re.compile(r"\b(?:rowspan|colspan)\s*=", re.IGNORECASE)
PDF_VISUAL_EMBED_PATTERN = re.compile(
    r"<(?:img|svg|figure|object|canvas)\b", re.IGNORECASE
)
PDF_HTML_TABLE_PATTERN = re.compile(r"<table\b", re.IGNORECASE)
WHITESPACE_PATTERN = re.compile(r"\s+")
# MinerU 对同一视觉宽单元格偶尔会生成多个仅空白位置不同的相邻 HTML 单元格。
# 短值（如“否”“1”）在真实表格中相邻重复的概率较高，不能仅凭文本合并；长文本
# 达到该阈值后才启用空白无关比较。阈值只影响发送给 LLM 的展示投影，不修改原网格。
PROMPT_DUPLICATE_TEXT_MIN_CHARACTERS = 12
MINERU_CONTENT_LIST_ARTIFACT_NAME = "content_list.json"
MINERU_TABLE_CAPTION_SOURCE_POINTER_PATTERN = re.compile(
    r"^/\d+/table_caption(?:/\d+)?$"
)
DEVICE_NAME_KEYWORD = "设备名称"
TABLE_GROUP_VISIBLE_TEXT_BREAK_TYPES = frozenset(
    {
        DocumentBlockType.TITLE,
        DocumentBlockType.TEXT,
        DocumentBlockType.LIST,
        DocumentBlockType.EQUATION,
        DocumentBlockType.OTHER,
    }
)


class TenderSectionBoundaryError(ValueError):
    """正文章节起点无法唯一、可信地定位。"""


class TenderSectionBoundarySourceKind(StrEnum):
    """章节边界的可信结构来源；不携带正文或原始解析响应。"""

    TITLE = "TITLE"
    TABLE_CAPTION = "TABLE_CAPTION"


class CandidateReason(StrEnum):
    TITLE = "TITLE"
    BOLD = "BOLD"
    KEYWORD = "KEYWORD"


@dataclass(frozen=True, slots=True)
class LocatedDocumentBlock:
    order: int
    physical_page_number: int | None
    block: DocumentBlock


@dataclass(frozen=True, slots=True)
class TenderSectionBody:
    blocks: tuple[LocatedDocumentBlock, ...]
    start_line_index: int = 0
    end_boundary: LocatedDocumentBlock | None = None
    start_source_kind: TenderSectionBoundarySourceKind = (
        TenderSectionBoundarySourceKind.TITLE
    )
    end_source_kind: TenderSectionBoundarySourceKind | None = None


@dataclass(frozen=True, slots=True)
class TenderBoldLine:
    block_id: str
    line_index: int
    text: str


@dataclass(frozen=True, slots=True)
class TenderCandidateLine:
    line_id: str
    text: str
    reasons: tuple[CandidateReason, ...]
    order: int
    source_ref: TenderSourceReference
    heading_level: int | None = None


@dataclass(frozen=True, slots=True)
class TenderContentRange:
    """设备参数区间在章节块中的半开边界；结束行为空时结束块整体排除。"""

    start_block_index: int
    start_line_index: int
    end_block_index: int
    end_line_index: int | None = None


@dataclass(frozen=True, slots=True)
class TenderTableCell:
    cell_id: str
    row: int
    column: int
    text: str
    source_ref: TenderSourceReference
    origin_cell_id: str


@dataclass(frozen=True, slots=True)
class TenderTableGrid:
    block_id: str
    rows: tuple[tuple[TenderTableCell, ...], ...]


@dataclass(frozen=True, slots=True)
class TenderTableFragment:
    """一张物理页上的原始表格块及其未重编号逻辑网格。"""

    located: LocatedDocumentBlock
    grid: TenderTableGrid

    @property
    def block(self) -> DocumentBlock:
        return self.located.block

    @property
    def physical_page_number(self) -> int | None:
        return self.located.physical_page_number


@dataclass(frozen=True, slots=True)
class TenderTableGroup:
    """程序按跨页规则确认属于同一张表的一个或多个物理片段。"""

    group_id: str
    fragments: tuple[TenderTableFragment, ...]
    grid: TenderTableGrid

    def global_row_index(self, block_id: str, source_row_index: int) -> int | None:
        """把视觉模型返回的原块局部行号映射到组合网格行号。"""
        for row_index, row in enumerate(self.grid.rows):
            if any(
                cell.source_ref.block_id == block_id
                and cell.source_ref.table_row == source_row_index
                for cell in row
            ):
                return row_index
        return None

    def fragment(self, block_id: str) -> TenderTableFragment | None:
        return next(
            (item for item in self.fragments if item.block.id == block_id),
            None,
        )


@dataclass(frozen=True, slots=True)
class TenderAnnexTableBinding:
    """附表候选与其后首个参数网格的确定性绑定。"""

    binding_id: str
    grid: TenderTableGrid


@dataclass(frozen=True, slots=True)
class _RawGridCell:
    text: str
    origin_row: int
    origin_column: int


class TenderSourceFidelityError(ValueError):
    """LLM 输出引用越界或未逐字来自本次输入原文。"""


class TenderSourceFidelityValidator:
    """在 LLM 输出边界验证所有 ID 与原文连续片段，Prompt 不能替代此校验。"""

    @staticmethod
    def validate_device_name(
        device_name: str,
        source_ids: tuple[str, ...],
        sources: dict[str, str],
    ) -> None:
        if not source_ids or not set(source_ids).issubset(sources):
            raise TenderSourceFidelityError(
                "device source is outside the input whitelist"
            )
        if not any(device_name in sources[source_id] for source_id in source_ids):
            raise TenderSourceFidelityError(
                "device name must occur in a cited source"
            )

    @staticmethod
    def validate_facts(facts: tuple[object, ...], sources: dict[str, str]) -> None:
        # 事实提取调用的上游契约保证证据域已经包含目标设备参数。空数组因此不是
        # “没有参数”的正常结论，而是模型遗漏了应提取事实，必须复用原文忠实度
        # 的有界重试预算重新请求；保留专用异常也避免被误归类为网络或 JSON 错误。
        if not facts:
            raise TenderSourceFidelityError("fact output must not be empty")
        for fact in facts:
            source_ids = tuple(getattr(fact, "source_ids"))
            if not source_ids or not set(source_ids).issubset(sources):
                raise TenderSourceFidelityError(
                    "fact source is outside the input whitelist"
                )
            source_text = "\n".join(sources[source_id] for source_id in source_ids)
            kind = getattr(getattr(fact, "kind"), "value", getattr(fact, "kind"))
            if kind == "KEY_VALUE":
                if (
                    getattr(fact, "key_text") not in source_text
                    or getattr(fact, "value_text") not in source_text
                ):
                    raise TenderSourceFidelityError(
                        "fact key/value must occur in cited source text"
                    )
            elif getattr(fact, "statement_text") not in source_text:
                raise TenderSourceFidelityError(
                    "fact statement must occur in cited source text"
                )


class TenderSectionBodyExtractor:
    """把章节目录结论可靠映射到正文，并按同编号单位截取。"""

    def extract(
        self,
        document: DocumentIR,
        selected: TenderTopLevelSection,
    ) -> TenderSectionBody:
        located = self._flatten(document)
        by_id = {item.block.id: item for item in located}
        source = by_id.get(selected.source_block_id)
        start: LocatedDocumentBlock | None = None
        start_line_index = 0

        if source is not None and source.block.type is DocumentBlockType.TITLE:
            line_index = self._matching_line(source.block, selected.identifier)
            if line_index is not None:
                start = source
                start_line_index = line_index
        elif source is not None and source.block.type is DocumentBlockType.INDEX:
            target = source.block.target_bookmark
            if target:
                matches = [
                    item
                    for item in located
                    if item.block.type is DocumentBlockType.TITLE
                    and target in item.block.source.bookmark_names
                ]
                if len(matches) == 1:
                    start = matches[0]
                    start_line_index = self._matching_line(
                        start.block, selected.identifier
                    ) or 0

        if start is None:
            matches: list[tuple[LocatedDocumentBlock, int]] = []
            for item in located:
                if item.block.type is DocumentBlockType.TITLE:
                    line_index = self._matching_line(
                        item.block,
                        selected.identifier,
                    )
                    if line_index is not None:
                        matches.append((item, line_index))
                    continue
                if not self._is_pdf_table_caption(document, item.block):
                    continue
                heading = self._strict_semantic_heading(item.block.text)
                if (
                    heading is not None
                    and self._identity(heading[0])
                    == self._identity(selected.identifier)
                ):
                    matches.append((item, 0))
            if len(matches) != 1:
                raise TenderSectionBoundaryError(
                    "selected section body heading is missing or ambiguous"
                )
            start, start_line_index = matches[0]

        start_position = located.index(start)
        family = self._heading_family(selected.identifier)
        end_position = len(located)
        end_boundary: LocatedDocumentBlock | None = None
        # 同一严格语义标识若在起点之后出现于多个可信 TITLE/table_caption 块，无法
        # 证明哪一个才是真实章节切换点。宁可保留人工复核，也不能按首次出现猜测。
        strict_boundary_ids: dict[str, set[str]] = {}
        for item in located[start_position + 1 :]:
            for identifier, heading_family in self._strict_boundary_headings(
                document,
                item.block,
            ):
                if heading_family != family:
                    continue
                key = self._identity(identifier)
                strict_boundary_ids.setdefault(key, set()).add(item.block.id)
        if any(len(block_ids) > 1 for block_ids in strict_boundary_ids.values()):
            raise TenderSectionBoundaryError(
                "next section body heading is ambiguous"
            )

        for position in range(start_position + 1, len(located)):
            item = located[position]
            is_title_boundary = (
                item.block.type is DocumentBlockType.TITLE
                and any(
                    self._heading_family(line) == family
                    for line in item.block.text.splitlines()
                    if line.strip()
                )
            )
            caption_heading = (
                self._strict_semantic_heading(item.block.text)
                if self._is_pdf_table_caption(document, item.block)
                else None
            )
            is_caption_boundary = (
                caption_heading is not None
                and caption_heading[1] == family
            )
            if is_title_boundary or is_caption_boundary:
                end_position = position
                end_boundary = item
                break
        return TenderSectionBody(
            blocks=tuple(located[start_position:end_position]),
            start_line_index=start_line_index,
            end_boundary=end_boundary,
            start_source_kind=self._boundary_source_kind(document, start.block),
            end_source_kind=(
                self._boundary_source_kind(document, end_boundary.block)
                if end_boundary is not None
                else None
            ),
        )

    @classmethod
    def _strict_boundary_headings(
        cls,
        document: DocumentIR,
        block: DocumentBlock,
    ) -> tuple[tuple[str, tuple[str, object]], ...]:
        """返回可参与边界唯一性检查的完整语义标题，不接受包含式正文。"""
        if block.type is DocumentBlockType.TITLE:
            headings = tuple(
                heading
                for line in block.text.splitlines()
                if line.strip()
                for heading in (cls._strict_semantic_heading(line),)
                if heading is not None
            )
            return headings
        if not cls._is_pdf_table_caption(document, block):
            return ()
        heading = cls._strict_semantic_heading(block.text)
        return (heading,) if heading is not None else ()

    @classmethod
    def _strict_semantic_heading(
        cls,
        value: str,
    ) -> tuple[str, tuple[str, object]] | None:
        """解析首尾锚定的完整语义标题，并返回原文标识及既有标题族。"""
        normalized = unicodedata.normalize("NFKC", html_module.unescape(value)).strip()
        if not normalized or len(normalized.splitlines()) != 1:
            return None
        match = STRICT_SEMANTIC_HEADING_PATTERN.fullmatch(normalized)
        if match is None:
            return None
        identifier = WHITESPACE_PATTERN.sub("", match.group("identifier"))
        return identifier, ("semantic", match.group("unit"))

    @staticmethod
    def _is_pdf_table_caption(
        document: DocumentIR,
        block: DocumentBlock,
    ) -> bool:
        """只信任 PDF content_list 中带确定性 JSON 指针的 table_caption。"""
        return (
            document.pagination_kind is DocumentPaginationKind.PHYSICAL
            and block.type is DocumentBlockType.TEXT
            and block.source.artifact == MINERU_CONTENT_LIST_ARTIFACT_NAME
            and MINERU_TABLE_CAPTION_SOURCE_POINTER_PATTERN.fullmatch(
                block.source.source_pointer
            )
            is not None
        )

    @classmethod
    def _boundary_source_kind(
        cls,
        document: DocumentIR,
        block: DocumentBlock,
    ) -> TenderSectionBoundarySourceKind:
        if cls._is_pdf_table_caption(document, block):
            return TenderSectionBoundarySourceKind.TABLE_CAPTION
        return TenderSectionBoundarySourceKind.TITLE

    @staticmethod
    def _flatten(document: DocumentIR) -> list[LocatedDocumentBlock]:
        result: list[LocatedDocumentBlock] = []
        for page in document.pages:
            for block in page.blocks:
                result.append(
                    LocatedDocumentBlock(
                        order=len(result),
                        physical_page_number=page.physical_page_number,
                        block=block,
                    )
                )
        return result

    @classmethod
    def _matching_line(cls, block: DocumentBlock, identifier: str) -> int | None:
        wanted = cls._identity(identifier)
        for index, line in enumerate(block.text.splitlines()):
            if wanted and wanted in cls._identity(line):
                return index
        return None

    @staticmethod
    def _identity(value: str) -> str:
        return "".join(unicodedata.normalize("NFKC", value).split()).casefold()

    @classmethod
    def _heading_family(cls, value: str) -> tuple[str, object] | None:
        normalized = unicodedata.normalize("NFKC", html_module.unescape(value))
        semantic = SEMANTIC_HEADING_PATTERN.search(normalized)
        if semantic is not None:
            return ("semantic", semantic.group("unit"))
        numeric = NUMERIC_HEADING_PATTERN.match(normalized)
        if numeric is not None:
            return ("numeric", numeric.group("number").replace("．", ".").count(".") + 1)
        if CHINESE_ENUM_HEADING_PATTERN.match(normalized) is not None:
            return ("chinese-enum", 1)
        if ROMAN_HEADING_PATTERN.match(normalized) is not None:
            return ("roman", 1)
        return None


class TenderDeviceCandidateExtractor:
    """按附表优先级把章节候选拆成互不混淆的两组。"""

    _excluded = frozenset(
        {
            DocumentBlockType.INDEX,
            DocumentBlockType.TABLE,
            DocumentBlockType.PAGE_NUMBER,
            DocumentBlockType.IMAGE,
        }
    )

    def extract_annex_candidates(
        self,
        body: TenderSectionBody,
    ) -> tuple[TenderCandidateLine, ...]:
        """只返回正文中包含字面量“附表”的非表格行。"""
        candidates: list[TenderCandidateLine] = []
        order = 0
        for block_position, located in enumerate(body.blocks):
            block = located.block
            if block.type is DocumentBlockType.TABLE:
                # MinerU 可能把跨页的多张视觉表合并为一个 HTML TABLE，附表标题因而
                # 成为表内逻辑行。这里在结构解析后逐行检查，并把被列边界拆开的中文
                # 片段按阅读顺序无分隔拼回，设备名才能保持为连续原文。
                try:
                    grid = TenderTableGridParser().parse(block)
                except ValueError:
                    # 非法网格仍由后续表格路径记录 TABLE_GRID_INVALID；此处不从原始
                    # HTML 猜测行边界，避免把标签或跨行内容发给 LLM。
                    order += 1
                    continue
                for row_index, row in enumerate(grid.rows):
                    text = _annex_row_text(row)
                    if _is_annex_table_heading(text):
                        candidates.append(
                            TenderCandidateLine(
                                line_id=f"{block.id}:r{row_index}",
                                text=text,
                                reasons=(CandidateReason.KEYWORD,),
                                order=order,
                                source_ref=TenderSourceReference(
                                    block_id=block.id,
                                    source_pointer=block.source.source_pointer,
                                    physical_page_number=located.physical_page_number,
                                    table_row=row_index,
                                ),
                            )
                        )
                    order += 1
                continue
            if block.type in self._excluded:
                continue
            for line_index, raw_line in enumerate(block.text.splitlines()):
                if block_position == 0 and line_index < body.start_line_index:
                    continue
                text = raw_line.strip()
                if not text:
                    continue
                if ANNEX_KEYWORD in text:
                    candidates.append(
                        self._candidate(
                            located,
                            line_index=line_index,
                            text=text,
                            reasons=(CandidateReason.KEYWORD,),
                            order=order,
                            heading_level=(
                                block.level or DEFAULT_HEADING_LEVEL
                                if block.type is DocumentBlockType.TITLE
                                else None
                            ),
                        )
                    )
                order += 1
        return tuple(candidates)

    def extract_heading_bold_candidates(
        self,
        body: TenderSectionBody,
        *,
        bold_lines: tuple[TenderBoldLine, ...] = (),
    ) -> tuple[TenderCandidateLine, ...]:
        """返回 TITLE 与有效整行粗体，并为粗体继承最近父标题层级。"""
        bold_keys = {(item.block_id, item.line_index) for item in bold_lines}
        candidates: list[TenderCandidateLine] = []
        inherited_heading_level: int | None = None
        order = 0
        for block_position, located in enumerate(body.blocks):
            block = located.block
            if block.type in self._excluded:
                continue
            if block.type is DocumentBlockType.TITLE:
                inherited_heading_level = block.level or DEFAULT_HEADING_LEVEL
            for line_index, raw_line in enumerate(block.text.splitlines()):
                if block_position == 0 and line_index < body.start_line_index:
                    continue
                text = raw_line.strip()
                if not text:
                    continue
                reasons: list[CandidateReason] = []
                if block.type is DocumentBlockType.TITLE:
                    reasons.append(CandidateReason.TITLE)
                if (block.id, line_index) in bold_keys:
                    reasons.append(CandidateReason.BOLD)
                if not reasons:
                    order += 1
                    continue
                candidates.append(
                    self._candidate(
                        located,
                        line_index=line_index,
                        text=text,
                        reasons=tuple(reasons),
                        order=order,
                        heading_level=inherited_heading_level,
                    )
                )
                order += 1
        return tuple(candidates)

    def extract(
        self,
        body: TenderSectionBody,
        *,
        bold_lines: tuple[TenderBoldLine, ...] = (),
    ) -> tuple[TenderCandidateLine, ...]:
        """兼容旧调用方；新编排必须按两个显式方法分别执行优先级。"""
        merged = {
            item.line_id: item
            for item in (
                *self.extract_annex_candidates(body),
                *self.extract_heading_bold_candidates(body, bold_lines=bold_lines),
            )
        }
        return tuple(sorted(merged.values(), key=lambda item: item.order))

    @staticmethod
    def _candidate(
        located: LocatedDocumentBlock,
        *,
        line_index: int,
        text: str,
        reasons: tuple[CandidateReason, ...],
        order: int,
        heading_level: int | None,
    ) -> TenderCandidateLine:
        block = located.block
        return TenderCandidateLine(
            line_id=f"{block.id}:{line_index}",
            text=text,
            reasons=reasons,
            order=order,
            source_ref=TenderSourceReference(
                block_id=block.id,
                source_pointer=block.source.source_pointer,
                physical_page_number=located.physical_page_number,
                line_index=line_index,
            ),
            heading_level=heading_level,
        )


class TenderDeviceContentSegmenter:
    """根据下一设备与标题层级确定单设备参数区间。"""

    def locate(
        self,
        body: TenderSectionBody,
        start: TenderCandidateLine,
        next_device: TenderCandidateLine | None,
    ) -> TenderContentRange:
        block_positions = {
            located.block.id: index for index, located in enumerate(body.blocks)
        }
        start_block_index = block_positions[start.source_ref.block_id]
        start_line_index = start.source_ref.line_index or 0
        end_block_index = len(body.blocks)
        end_line_index: int | None = None

        if next_device is not None:
            end_block_index = block_positions[next_device.source_ref.block_id]
            end_line_index = next_device.source_ref.line_index or 0

        if start.heading_level is not None:
            for block_index in range(start_block_index + 1, len(body.blocks)):
                block = body.blocks[block_index].block
                if (
                    block.type is DocumentBlockType.TITLE
                    and (block.level or DEFAULT_HEADING_LEVEL) <= start.heading_level
                    and block_index < end_block_index
                ):
                    end_block_index = block_index
                    end_line_index = None
                    break

        return TenderContentRange(
            start_block_index=start_block_index,
            start_line_index=start_line_index,
            end_block_index=end_block_index,
            end_line_index=end_line_index,
        )


class TenderTableLocator:
    """按 DocumentIR 阅读顺序查找候选行之后的第一张表。"""

    @staticmethod
    def first_after(
        body: TenderSectionBody,
        candidate: TenderCandidateLine,
    ) -> LocatedDocumentBlock | None:
        block_positions = {
            located.block.id: index for index, located in enumerate(body.blocks)
        }
        start = block_positions[candidate.source_ref.block_id]
        return next(
            (
                located
                for located in body.blocks[start + 1 :]
                if located.block.type is DocumentBlockType.TABLE
            ),
            None,
        )


class TenderTableMarkdownSerializer:
    """把逻辑网格转成稳定 Markdown；来源 ID 仍由独立白名单承载。"""

    def serialize(self, grid: TenderTableGrid) -> str:
        if not grid.rows:
            raise ValueError("cannot serialize an empty table")
        # 展示投影按视觉单元格去重后可能出现真正的合并标题行，Markdown 本身不支持
        # colspan，因此统一按最大视觉列数在右侧补空值，保证发送给 LLM 的表仍为矩形。
        width = max(len(row) for row in grid.rows)
        lines = [self._row(grid.rows[0], width)]
        lines.append("| " + " | ".join("---" for _ in range(width)) + " |")
        lines.extend(self._row(row, width) for row in grid.rows[1:])
        return "\n".join(lines)

    @classmethod
    def _row(cls, row: tuple[TenderTableCell, ...], width: int) -> str:
        values = [cls._escape(cell.text) for cell in row]
        values.extend("" for _ in range(width - len(row)))
        return "| " + " | ".join(values) + " |"

    @staticmethod
    def _escape(value: str) -> str:
        return (
            value.replace("\\", "\\\\")
            .replace("|", "\\|")
            .replace("\r\n", "<br>")
            .replace("\r", "<br>")
            .replace("\n", "<br>")
        )


class TenderTablePromptGridNormalizer:
    """生成仅供 LLM 阅读的去重网格，底层来源网格及单元格 ID 保持不变。"""

    def normalize(self, grid: TenderTableGrid) -> TenderTableGrid:
        normalized_rows: list[tuple[TenderTableCell, ...]] = []
        for row in grid.rows:
            normalized_rows.append(self._normalize_row(row))
        return TenderTableGrid(
            block_id=grid.block_id,
            rows=tuple(normalized_rows),
        )

    @staticmethod
    def _normalize_row(
        row: tuple[TenderTableCell, ...],
    ) -> tuple[TenderTableCell, ...]:
        result: list[TenderTableCell] = []
        seen_origins: set[str] = set()
        previous_long_text: str | None = None
        for cell in row:
            # colspan 展开的逻辑格共享 origin_cell_id；无论文本长短都只保留首次出现，
            # 使一个 PDF 视觉单元格只对应一个外发证据 ID。
            if cell.origin_cell_id in seen_origins:
                continue
            seen_origins.add(cell.origin_cell_id)

            comparison_text = WHITESPACE_PATTERN.sub("", cell.text)
            comparable_long_text = (
                comparison_text
                if len(comparison_text) >= PROMPT_DUPLICATE_TEXT_MIN_CHARACTERS
                else None
            )
            # 上游有时会把同一宽单元格识别为多个独立格，并在不同位置插入空格。
            # 这里只折叠连续、长文本且去空白后完全相同的格，不做模糊相似度推断，
            # 避免把真实相邻的相同短值或含不同数字/符号的参数错误合并。
            if (
                comparable_long_text is not None
                and comparable_long_text == previous_long_text
            ):
                continue
            result.append(cell)
            previous_long_text = comparable_long_text
        return tuple(result)


class TenderTableGridSlicer:
    """以设备名逻辑行切表，每段重复表头且忽略首设备名前缀。"""

    @staticmethod
    def slice_by_device_rows(
        grid: TenderTableGrid,
        device_rows: tuple[int, ...],
    ) -> tuple[TenderTableGrid, ...]:
        if not device_rows:
            return ()
        if tuple(sorted(set(device_rows))) != device_rows:
            raise ValueError("device rows must be strictly increasing")
        if device_rows[0] <= 0 or device_rows[-1] >= len(grid.rows):
            raise ValueError("device rows must reference table data rows")
        result: list[TenderTableGrid] = []
        for index, start in enumerate(device_rows):
            end = device_rows[index + 1] if index + 1 < len(device_rows) else len(grid.rows)
            result.append(
                TenderTableGrid(
                    block_id=grid.block_id,
                    rows=(grid.rows[0], *grid.rows[start:end]),
                )
            )
        return tuple(result)

    @staticmethod
    def prefer_later_adjacent_rows(device_rows: tuple[int, ...]) -> tuple[int, ...]:
        """连续设备行只保留最后一行，防止同一视觉标题被重复当成设备。"""
        if tuple(sorted(set(device_rows))) != device_rows:
            raise ValueError("device rows must be strictly increasing")
        retained: list[int] = []
        for row_index in device_rows:
            if retained and row_index == retained[-1] + 1:
                retained[-1] = row_index
            else:
                retained.append(row_index)
        return tuple(retained)


class TenderDeviceNameCellMatcher:
    """只确定性查找包含“设备名称”的原始视觉单元格。"""

    @staticmethod
    def find(grid: TenderTableGrid) -> tuple[TenderTableCell, ...]:
        result: list[TenderTableCell] = []
        seen_origins: set[str] = set()
        for row in grid.rows:
            for cell in row:
                if cell.origin_cell_id in seen_origins:
                    continue
                seen_origins.add(cell.origin_cell_id)
                normalized = unicodedata.normalize("NFKC", cell.text)
                comparison = "".join(normalized.split())
                if DEVICE_NAME_KEYWORD in comparison:
                    result.append(cell)
        return tuple(result)


class TenderCrossPageTableGrouper:
    """按物理页、表格边缘位置和中间文字块确定性组合 PDF 跨页表。"""

    def group(
        self,
        body: TenderSectionBody,
        grids_by_block_id: dict[str, TenderTableGrid],
    ) -> tuple[TenderTableGroup, ...]:
        entries = [
            (position, located, grids_by_block_id[located.block.id])
            for position, located in enumerate(body.blocks)
            if located.block.type is DocumentBlockType.TABLE
            and located.block.id in grids_by_block_id
        ]
        if not entries:
            return ()

        all_table_positions_by_page: dict[int | None, list[int]] = {}
        for position, located in enumerate(body.blocks):
            if located.block.type is DocumentBlockType.TABLE:
                all_table_positions_by_page.setdefault(
                    located.physical_page_number, []
                ).append(position)

        grouped_entries: list[
            list[tuple[int, LocatedDocumentBlock, TenderTableGrid]]
        ] = []
        current = [entries[0]]
        for entry in entries[1:]:
            if self._continues_across_page(
                body,
                current[-1],
                entry,
                all_table_positions_by_page,
            ):
                current.append(entry)
            else:
                grouped_entries.append(current)
                current = [entry]
        grouped_entries.append(current)
        return tuple(self._build_group(items) for items in grouped_entries)

    @staticmethod
    def _continues_across_page(
        body: TenderSectionBody,
        previous: tuple[int, LocatedDocumentBlock, TenderTableGrid],
        following: tuple[int, LocatedDocumentBlock, TenderTableGrid],
        table_positions_by_page: dict[int | None, list[int]],
    ) -> bool:
        previous_position, previous_located, _ = previous
        following_position, following_located, _ = following
        previous_page = previous_located.physical_page_number
        following_page = following_located.physical_page_number
        if (
            previous_page is None
            or following_page is None
            or following_page != previous_page + 1
        ):
            return False
        if previous_position != max(table_positions_by_page.get(previous_page, ())):
            return False
        if following_position != min(table_positions_by_page.get(following_page, ())):
            return False
        return not any(
            located.block.type in TABLE_GROUP_VISIBLE_TEXT_BREAK_TYPES
            and bool(located.block.text.strip())
            for located in body.blocks[previous_position + 1 : following_position]
        )

    @classmethod
    def _build_group(
        cls,
        entries: list[tuple[int, LocatedDocumentBlock, TenderTableGrid]],
    ) -> TenderTableGroup:
        fragments = tuple(
            TenderTableFragment(located=located, grid=grid)
            for _, located, grid in entries
        )
        header = entries[0][2].rows[0]
        combined_rows: list[tuple[TenderTableCell, ...]] = []
        for fragment_index, (_, _, grid) in enumerate(entries):
            rows = grid.rows
            if fragment_index > 0 and rows and cls._rows_equal(header, rows[0]):
                rows = rows[1:]
            for row in rows:
                global_row = len(combined_rows)
                combined_rows.append(
                    tuple(
                        replace(cell, row=global_row, column=column_index)
                        for column_index, cell in enumerate(row)
                    )
                )
        group_id = "table-group:" + "+".join(
            fragment.block.id for fragment in fragments
        )
        return TenderTableGroup(
            group_id=group_id,
            fragments=fragments,
            grid=TenderTableGrid(block_id=group_id, rows=tuple(combined_rows)),
        )

    @staticmethod
    def _rows_equal(
        left: tuple[TenderTableCell, ...],
        right: tuple[TenderTableCell, ...],
    ) -> bool:
        def normalize(row: tuple[TenderTableCell, ...]) -> tuple[str, ...]:
            projected = TenderTablePromptGridNormalizer._normalize_row(row)
            return tuple(
                "".join(unicodedata.normalize("NFKC", cell.text).split())
                for cell in projected
            )

        return normalize(left) == normalize(right)


class TenderTableVisualRouter:
    """仅当表格可可靠转换为文字网格时继续原有文本提取。"""

    @staticmethod
    def requires_vision(block: DocumentBlock, file_format: DocumentFormat) -> bool:
        if block.type is not DocumentBlockType.TABLE:
            raise ValueError("visual table routing requires a TABLE block")
        if file_format is DocumentFormat.DOCX and block.table_layout is not TableLayoutKind.SIMPLE:
            # 旧 DocumentIR 未记录结构时保持未知，保守地回到原表视觉路径。
            return True
        text = block.text.strip()
        if not text:
            return True
        if file_format is DocumentFormat.PDF:
            if PDF_VISUAL_SPAN_PATTERN.search(text) is not None:
                return True
            if PDF_VISUAL_EMBED_PATTERN.search(text) is not None:
                return True
            if len(PDF_HTML_TABLE_PATTERN.findall(text)) > 1:
                return True
        try:
            TenderTableGridParser().parse(block)
        except ValueError:
            return True
        return False


class TenderTableGridParser:
    """把 HTML 或管道表格转换为带稳定单元格 ID 的逻辑网格。"""

    def parse(self, block: DocumentBlock) -> TenderTableGrid:
        if block.type is not DocumentBlockType.TABLE:
            raise ValueError("table parser requires a TABLE block")
        stripped = block.text.strip()
        raw_rows = (
            self._parse_html(stripped)
            if "<table" in stripped.casefold()
            else self._parse_pipe(stripped)
        )
        if not raw_rows:
            raise ValueError("table does not contain a usable grid")
        rows = tuple(
            tuple(
                TenderTableCell(
                    cell_id=f"{block.id}:r{row_index}c{column_index}",
                    row=row_index,
                    column=column_index,
                    text=cell.text,
                    source_ref=TenderSourceReference(
                        block_id=block.id,
                        source_pointer=block.source.source_pointer,
                        table_row=cell.origin_row,
                        table_column=cell.origin_column,
                    ),
                    origin_cell_id=(
                        f"{block.id}:r{cell.origin_row}c{cell.origin_column}"
                    ),
                )
                for column_index, cell in enumerate(row)
            )
            for row_index, row in enumerate(raw_rows)
        )
        return TenderTableGrid(block_id=block.id, rows=rows)

    @staticmethod
    def _parse_pipe(value: str) -> tuple[tuple[_RawGridCell, ...], ...]:
        rows: list[tuple[_RawGridCell, ...]] = []
        width: int | None = None
        for line in value.splitlines():
            line = line.strip().strip("|")
            if "|" not in line:
                return ()
            cells = tuple(
                cell.strip().replace("\\|", "|")
                for cell in UNESCAPED_PIPE_PATTERN.split(line)
            )
            if all(PIPE_SEPARATOR_PATTERN.fullmatch(cell) for cell in cells):
                continue
            width = width or len(cells)
            if len(cells) != width:
                return ()
            logical_row = len(rows)
            rows.append(
                tuple(
                    _RawGridCell(
                        text=cell,
                        origin_row=logical_row,
                        origin_column=column,
                    )
                    for column, cell in enumerate(cells)
                )
            )
        return tuple(rows)

    @staticmethod
    def _parse_html(value: str) -> tuple[tuple[_RawGridCell, ...], ...]:
        try:
            root = html.fromstring(value)
        except (etree.ParserError, ValueError):
            return ()
        table = root if root.tag.casefold() == "table" else root.find(".//table")
        if table is None:
            return ()
        grid: list[list[_RawGridCell | None]] = []
        rowspans: dict[int, tuple[_RawGridCell, int]] = {}
        for row_index, row in enumerate(table.xpath(".//tr")):
            values: list[_RawGridCell | None] = []
            column = 0
            cells = row.xpath("./th|./td")
            while column in rowspans:
                text, remaining = rowspans[column]
                values.append(text)
                if remaining <= 1:
                    del rowspans[column]
                else:
                    rowspans[column] = (text, remaining - 1)
                column += 1
            for cell in cells:
                while column in rowspans:
                    text, remaining = rowspans[column]
                    values.append(text)
                    if remaining <= 1:
                        del rowspans[column]
                    else:
                        rowspans[column] = (text, remaining - 1)
                    column += 1
                text = " ".join(cell.text_content().split())
                colspan = max(int(cell.get("colspan", "1")), 1)
                rowspan = max(int(cell.get("rowspan", "1")), 1)
                raw_cell = _RawGridCell(
                    text=text,
                    origin_row=row_index,
                    origin_column=column,
                )
                for offset in range(colspan):
                    values.append(raw_cell)
                    if rowspan > 1:
                        rowspans[column + offset] = (raw_cell, rowspan - 1)
                column += colspan
            # 最后一枚真实单元格之后仍可能存在上一行延伸下来的 rowspan。
            last_pending_column = max(rowspans, default=-1)
            while column <= last_pending_column:
                if column not in rowspans:
                    values.append(None)
                    column += 1
                    continue
                inherited, remaining = rowspans[column]
                values.append(inherited)
                if remaining <= 1:
                    del rowspans[column]
                else:
                    rowspans[column] = (inherited, remaining - 1)
                column += 1
            grid.append(values)
        width = max((len(row) for row in grid), default=0)
        if width == 0:
            return ()
        return tuple(
            tuple(
                cell
                or _RawGridCell(
                    text="",
                    origin_row=row_index,
                    origin_column=column_index,
                )
                for column_index, cell in enumerate(
                    row + [None] * (width - len(row))
                )
            )
            for row_index, row in enumerate(grid)
        )


class TenderAnnexTableResolver:
    """同时解析独立 PDF/DOCX 表题和 MinerU 大表内部的附表子表。"""

    def __init__(self, parser: TenderTableGridParser | None = None) -> None:
        self._parser = parser or TenderTableGridParser()

    def first_after(
        self,
        body: TenderSectionBody,
        candidate: TenderCandidateLine,
    ) -> TenderAnnexTableBinding | None:
        block_positions = {
            located.block.id: index for index, located in enumerate(body.blocks)
        }
        start_position = block_positions[candidate.source_ref.block_id]
        current = body.blocks[start_position]

        if (
            current.block.type is DocumentBlockType.TABLE
            and candidate.source_ref.table_row is not None
        ):
            grid = self._parser.parse(current.block)
            annex_row = candidate.source_ref.table_row
            if annex_row < 0 or annex_row >= len(grid.rows):
                raise ValueError("annex row is outside its table grid")
            end_row = self._next_annex_row(grid, annex_row + 1)
            rows = grid.rows[annex_row + 1 : end_row]
            if not rows:
                return None
            return TenderAnnexTableBinding(
                binding_id=f"{grid.block_id}:after-r{annex_row}",
                grid=TenderTableGrid(block_id=grid.block_id, rows=rows),
            )

        for located in body.blocks[start_position + 1 :]:
            if located.block.type is not DocumentBlockType.TABLE:
                continue
            grid = self._parser.parse(located.block)
            end_row = self._next_annex_row(grid, 0)
            rows = grid.rows[:end_row]
            if not rows:
                return None
            return TenderAnnexTableBinding(
                binding_id=f"{grid.block_id}:before-r{end_row}",
                grid=TenderTableGrid(block_id=grid.block_id, rows=rows),
            )
        return None

    @staticmethod
    def _next_annex_row(grid: TenderTableGrid, start_row: int) -> int:
        return next(
            (
                row_index
                for row_index in range(start_row, len(grid.rows))
                if _is_annex_table_heading(_annex_row_text(grid.rows[row_index]))
            ),
            len(grid.rows),
        )


def _annex_row_text(row: tuple[TenderTableCell, ...]) -> str:
    """把一条逻辑行还原为连续表题，并去掉 colspan 展开产生的重复来源格。"""
    parts: list[str] = []
    seen_origins: set[str] = set()
    for cell in row:
        if cell.origin_cell_id in seen_origins:
            continue
        seen_origins.add(cell.origin_cell_id)
        text = cell.text.strip()
        if text:
            parts.append(text)
    return "".join(parts)


def _is_annex_table_heading(value: str) -> bool:
    """表内仅识别附表标题；“详见附表”属于普通引用，不得据此切表。"""
    return ANNEX_TABLE_HEADING_PATTERN.match(value) is not None
