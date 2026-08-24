from __future__ import annotations

from dataclasses import dataclass
from typing import BinaryIO, Protocol, runtime_checkable

from app.business.bid_parsing.tender_device_library import TenderBoldLine
from app.domain.document_ir import DocumentIR
from app.domain.ori_document import DocumentFormat


@dataclass(frozen=True, slots=True)
class TenderTypographyResult:
    """与具体文档格式无关的字体证据提取结果。"""

    bold_lines: tuple[TenderBoldLine, ...] = ()
    review_issue_codes: tuple[str, ...] = ()


@runtime_checkable
class TenderTypographyExtractor(Protocol):
    def extract(self, stream: BinaryIO, document: DocumentIR, file_format: DocumentFormat) -> TenderTypographyResult: ...
