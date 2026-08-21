from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.application.ports.document_parser import ParsableDocument
from app.domain.bid_document_section import TenderTopLevelSection


@runtime_checkable
class DocxTenderDirectoryFallback(Protocol):
    """仅在现有 DOCX 目录候选为空时执行的本地兜底端口。"""

    async def extract(
        self,
        document: ParsableDocument,
    ) -> tuple[TenderTopLevelSection, ...]: ...

