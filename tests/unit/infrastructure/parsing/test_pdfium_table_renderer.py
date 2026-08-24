from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image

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
from app.infrastructure.parsing.pdfium_table_renderer import PdfiumTenderTableRenderer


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
