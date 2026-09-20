from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image

from app.application.ports.bid_table_vision import TableVisualRenderError
from app.business.bid_parsing.tender_device_library import (
    LocatedDocumentBlock,
    TenderTableFragment,
    TenderTableGroup,
    TenderTableGridParser,
)
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
)
from app.infrastructure.parsing.pdfium_table_renderer import (
    PdfiumIsolatedTableRenderer,
    PdfiumTenderTableRenderer,
)


def _pdf_bytes() -> BytesIO:
    image = Image.new("RGB", (200, 200), "white")
    stream = BytesIO()
    image.save(stream, format="PDF", resolution=72)
    stream.seek(0)
    return stream


def _two_page_pdf_bytes() -> BytesIO:
    first = Image.new("RGB", (200, 200), "white")
    second = Image.new("RGB", (200, 200), "white")
    stream = BytesIO()
    first.save(
        stream,
        format="PDF",
        resolution=72,
        save_all=True,
        append_images=(second,),
    )
    first.close()
    second.close()
    stream.seek(0)
    return stream


def _group(*, bbox=(250.0, 250.0, 750.0, 750.0)) -> TenderTableGroup:
    block = DocumentBlock(
        id="table-1",
        type=DocumentBlockType.TABLE,
        text="设备名称 | 参数\n设备名称：监护仪 | 1000Hz",
        bbox=bbox,
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer="/1",
            mineru_page_idx=0,
        ),
    )
    grid = TenderTableGridParser().parse(block)
    fragment = TenderTableFragment(
        located=LocatedDocumentBlock(
            order=0,
            physical_page_number=1,
            block=block,
        ),
        grid=grid,
    )
    return TenderTableGroup(
        group_id="table-group:table-1",
        fragments=(fragment,),
        grid=grid,
    )


def test_renderer_crops_normalized_bbox_and_returns_png_metadata() -> None:
    rendered = PdfiumTenderTableRenderer(
        render_dpi=72,
        max_image_bytes=1024 * 1024,
    ).render(_pdf_bytes(), _group())

    assert len(rendered) == 1
    assert rendered[0].source_block_id == "table-1"
    assert rendered[0].physical_page_number == 1
    assert rendered[0].source_row_count == 2
    with Image.open(BytesIO(rendered[0].png_bytes)) as crop:
        assert crop.format == "PNG"
        assert 90 <= crop.width < 200
        assert 90 <= crop.height < 200


@pytest.mark.parametrize("bbox", [None, (0.0, 0.0, 0.0, 100.0), (-1.0, 0.0, 10.0, 10.0)])
def test_renderer_rejects_missing_or_invalid_bbox(bbox) -> None:
    with pytest.raises(ValueError, match="bbox"):
        PdfiumTenderTableRenderer().render(_pdf_bytes(), _group(bbox=bbox))


def test_renderer_rejects_damaged_pdf_and_png_size_limit() -> None:
    with pytest.raises(ValueError, match="cannot be rendered"):
        PdfiumTenderTableRenderer().render(BytesIO(b"not-a-pdf"), _group())

    with pytest.raises(ValueError, match="size limit"):
        PdfiumTenderTableRenderer(max_image_bytes=1).render(
            _pdf_bytes(),
            _group(),
        )


def test_renderer_returns_one_complete_image_per_cross_page_fragment() -> None:
    first = _group().fragments[0]
    second_block = DocumentBlock(
        id="table-2",
        type=DocumentBlockType.TABLE,
        text="设备名称 | 参数\n设备名称：监护仪 | 2000Hz",
        bbox=(250.0, 250.0, 750.0, 750.0),
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer="/2",
            mineru_page_idx=1,
        ),
    )
    second_grid = TenderTableGridParser().parse(second_block)
    second = TenderTableFragment(
        located=LocatedDocumentBlock(
            order=1,
            physical_page_number=2,
            block=second_block,
        ),
        grid=second_grid,
    )
    group = TenderTableGroup(
        group_id="table-group:table-1+table-2",
        fragments=(first, second),
        grid=first.grid,
    )

    rendered = PdfiumTenderTableRenderer(render_dpi=72).render(
        _two_page_pdf_bytes(),
        group,
    )

    assert tuple(item.source_block_id for item in rendered) == (
        "table-1",
        "table-2",
    )
    assert tuple(item.physical_page_number for item in rendered) == (1, 2)


def test_pdf_visual_renderer_crops_table_without_a_text_grid() -> None:
    located = _group().fragments[0].located
    located = LocatedDocumentBlock(
        order=located.order,
        physical_page_number=located.physical_page_number,
        block=located.block.model_copy(update={"text": ""}),
    )

    image = PdfiumTenderTableRenderer(render_dpi=72).render_visual_block(
        _pdf_bytes(), located
    )

    assert image.source_block_id == "table-1"
    assert image.original_page_number == 1
    assert image.rendered_page_number == 1
    with Image.open(BytesIO(image.png_bytes)) as crop:
        assert crop.format == "PNG"


def test_isolated_docx_pdf_renderer_returns_every_page_without_original_page_number() -> None:
    images = PdfiumIsolatedTableRenderer(render_dpi=72).render(
        _two_page_pdf_bytes().getvalue(), source_block_id="docx-table"
    )

    assert tuple(image.rendered_page_number for image in images) == (1, 2)
    assert all(image.original_page_number is None for image in images)
    assert all(image.source_block_id == "docx-table" for image in images)


def test_visual_renderer_separates_unrenderable_pdf_from_invalid_table_location() -> None:
    located = _group().fragments[0].located
    with pytest.raises(TableVisualRenderError):
        PdfiumTenderTableRenderer().render_visual_block(BytesIO(b"broken PDF"), located)
    with pytest.raises(ValueError, match="bbox"):
        PdfiumTenderTableRenderer().render_visual_block(
            _pdf_bytes(),
            LocatedDocumentBlock(
                order=located.order,
                physical_page_number=located.physical_page_number,
                block=located.block.model_copy(update={"bbox": None}),
            ),
        )


def test_isolated_pdf_renderer_reports_corrupt_pdf_as_technical_failure() -> None:
    with pytest.raises(TableVisualRenderError):
        PdfiumIsolatedTableRenderer().render(b"broken PDF", source_block_id="docx-table")
