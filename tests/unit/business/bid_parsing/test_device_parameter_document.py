from __future__ import annotations

from app.business.bid_parsing.device_parameter_document import (
    DeviceParameterContentSegmenter,
    DeviceParameterTitleMarker,
    DeviceParameterTitleExtractor,
)
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
)


def _block(block_id: str, block_type: DocumentBlockType, text: str) -> DocumentBlock:
    return DocumentBlock(
        id=block_id,
        type=block_type,
        text=text,
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer=f"/{block_id}",
        ),
    )


def _document(*blocks: DocumentBlock) -> DocumentIR:
    return DocumentIR(
        schema_version="2.0",
        document_id="device-parameter-document",
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=blocks,
            ),
        ),
    )


def test_title_extractor_only_returns_non_blank_title_blocks_in_reading_order() -> None:
    document = _document(
        _block("preface", DocumentBlockType.TEXT, "说明"),
        _block("title-a", DocumentBlockType.TITLE, "  监护仪  "),
        _block("table", DocumentBlockType.TABLE, "| 参数 | 值 |"),
        _block("blank-title", DocumentBlockType.TITLE, "  "),
        _block("title-b", DocumentBlockType.TITLE, "呼吸机"),
    )

    candidates = DeviceParameterTitleExtractor().extract(document)

    assert [item.line_id for item in candidates] == ["title-a:title", "title-b:title"]
    assert [item.text for item in candidates] == ["监护仪", "呼吸机"]
    assert [item.order for item in candidates] == [1, 4]
    assert candidates[0].source_ref.physical_page_number == 1


def test_segmenter_uses_only_identified_device_titles_as_boundaries() -> None:
    document = _document(
        _block("preface", DocumentBlockType.TEXT, "文件说明"),
        _block("device-a", DocumentBlockType.TITLE, "监护仪"),
        _block("a-text", DocumentBlockType.TEXT, "用途：临床监护"),
        _block("nested", DocumentBlockType.TITLE, "技术参数"),
        _block("a-table", DocumentBlockType.TABLE, "| 参数 | 值 |"),
        _block("ambiguous", DocumentBlockType.TITLE, "监护仪和呼吸机"),
        _block("ambiguous-text", DocumentBlockType.TEXT, "无法确定归属"),
        _block("device-b", DocumentBlockType.TITLE, "呼吸机"),
        _block("b-text", DocumentBlockType.TEXT, "流量：10L/min"),
    )
    candidates = DeviceParameterTitleExtractor().extract(document)
    by_id = {item.line_id: item for item in candidates}
    markers = (
        DeviceParameterTitleMarker(by_id["device-a:title"], ("监护仪",)),
        DeviceParameterTitleMarker(by_id["nested:title"], ()),
        DeviceParameterTitleMarker(
            by_id["ambiguous:title"],
            ("监护仪", "呼吸机"),
        ),
        DeviceParameterTitleMarker(by_id["device-b:title"], ("呼吸机",)),
    )

    segments = DeviceParameterContentSegmenter().segment(document, markers)

    assert [item.device_name for item in segments] == ["监护仪", "呼吸机"]
    assert [block.block.id for block in segments[0].blocks] == [
        "a-text",
        "nested",
        "a-table",
    ]
    assert [block.block.id for block in segments[1].blocks] == ["b-text"]
    assert all(
        block.block.id != "ambiguous-text"
        for segment in segments
        for block in segment.blocks
    )


def test_repeated_single_device_titles_produce_mergeable_independent_segments() -> None:
    document = _document(
        _block("device-a-1", DocumentBlockType.TITLE, "监护仪"),
        _block("facts-1", DocumentBlockType.TEXT, "重量：5kg"),
        _block("device-a-2", DocumentBlockType.TITLE, "监护仪技术要求"),
        _block("facts-2", DocumentBlockType.TEXT, "重量：6kg"),
    )
    candidates = DeviceParameterTitleExtractor().extract(document)
    markers = tuple(
        DeviceParameterTitleMarker(candidate, ("监护仪",))
        for candidate in candidates
    )

    segments = DeviceParameterContentSegmenter().segment(document, markers)

    assert [segment.device_name for segment in segments] == ["监护仪", "监护仪"]
    assert [[item.block.id for item in segment.blocks] for segment in segments] == [
        ["facts-1"],
        ["facts-2"],
    ]
