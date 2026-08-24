from __future__ import annotations

from dataclasses import dataclass

from app.business.bid_parsing.tender_device_library import (
    CandidateReason,
    LocatedDocumentBlock,
    TenderCandidateLine,
)
from app.domain.bid_device_library import TenderSourceReference
from app.domain.document_ir import DocumentBlockType, DocumentIR


@dataclass(frozen=True, slots=True)
class DeviceParameterTitleMarker:
    """LLM 对一个可信 TITLE 块返回的设备名白名单。"""

    candidate: TenderCandidateLine
    device_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DeviceParameterContentSegment:
    """唯一设备标题之后、下一个设备标题之前的半开内容区间。"""

    device_name: str
    title: TenderCandidateLine
    blocks: tuple[LocatedDocumentBlock, ...]


class DeviceParameterTitleExtractor:
    """只从统一 DocumentIR 的 TITLE 块构造 LLM 候选，不做文本猜测。"""

    def extract(self, document: DocumentIR) -> tuple[TenderCandidateLine, ...]:
        candidates: list[TenderCandidateLine] = []
        for located in flatten_document(document):
            block = located.block
            if block.type is not DocumentBlockType.TITLE:
                continue
            text = block.text.strip()
            if not text:
                continue
            candidates.append(
                TenderCandidateLine(
                    line_id=f"{block.id}:title",
                    text=text,
                    reasons=(CandidateReason.TITLE,),
                    order=located.order,
                    source_ref=TenderSourceReference(
                        block_id=block.id,
                        source_pointer=block.source.source_pointer,
                        physical_page_number=located.physical_page_number,
                    ),
                    heading_level=block.level,
                )
            )
        return tuple(candidates)


class DeviceParameterContentSegmenter:
    """只以 LLM 识别到设备名的 TITLE 作为设备区间边界。"""

    def segment(
        self,
        document: DocumentIR,
        markers: tuple[DeviceParameterTitleMarker, ...],
    ) -> tuple[DeviceParameterContentSegment, ...]:
        located = flatten_document(document)
        positions = {item.block.id: item.order for item in located}
        boundary_markers = tuple(
            sorted(
                (marker for marker in markers if marker.device_names),
                key=lambda marker: marker.candidate.order,
            )
        )
        line_ids = [marker.candidate.line_id for marker in markers]
        if len(set(line_ids)) != len(line_ids):
            raise ValueError("device parameter title markers must be unique")
        for marker in markers:
            actual_order = positions.get(marker.candidate.source_ref.block_id)
            if actual_order is None or actual_order != marker.candidate.order:
                raise ValueError("device parameter title marker is outside the document")

        result: list[DeviceParameterContentSegment] = []
        for marker_index, marker in enumerate(boundary_markers):
            end_order = (
                boundary_markers[marker_index + 1].candidate.order
                if marker_index + 1 < len(boundary_markers)
                else len(located)
            )
            # 多设备标题仍是防泄漏边界，但其区间不猜测归属。
            if len(marker.device_names) != 1:
                continue
            result.append(
                DeviceParameterContentSegment(
                    device_name=marker.device_names[0],
                    title=marker.candidate,
                    blocks=located[marker.candidate.order + 1 : end_order],
                )
            )
        return tuple(result)


def flatten_document(document: DocumentIR) -> tuple[LocatedDocumentBlock, ...]:
    """按页和块的 DocumentIR 原始顺序生成稳定全局块序号。"""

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
    return tuple(result)
