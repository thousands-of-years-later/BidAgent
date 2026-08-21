from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.agents.bid_document_section_output_schemas import (
    BidDocumentSectionSelectionOutput,
)
from app.domain.bid_document_section import TenderTopLevelSection


@runtime_checkable
class BidDocumentSectionSelector(Protocol):
    """从确定性的目录候选白名单中选择设备参数章节。"""

    @property
    def model_name(self) -> str: ...

    async def select_section(
        self,
        sections: tuple[TenderTopLevelSection, ...],
    ) -> BidDocumentSectionSelectionOutput: ...
