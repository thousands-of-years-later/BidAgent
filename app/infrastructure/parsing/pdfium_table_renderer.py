from __future__ import annotations

from io import BytesIO
from typing import BinaryIO

from PIL import Image
import pypdfium2 as pdfium

from app.application.ports.bid_table_vision import RenderedTenderTableImage
from app.business.bid_parsing.tender_device_library import TenderTableGroup
from app.shared.constants import (
    DEFAULT_VISION_MAX_IMAGE_BYTES,
    DEFAULT_VISION_RENDER_DPI,
)


PDF_POINTS_PER_INCH = 72
MINERU_BBOX_NORMALIZATION_EDGE = 1_000.0
TABLE_CROP_PADDING_RATIO = 0.01
MINIMUM_TABLE_CROP_PADDING_PIXELS = 2


class PdfiumTenderTableRenderer:
    """把 PDF 中指定 MinerU 表格 bbox 渲染为受限 PNG，不保存临时图片。"""

    def __init__(
        self,
        *,
        render_dpi: int = DEFAULT_VISION_RENDER_DPI,
        max_image_bytes: int = DEFAULT_VISION_MAX_IMAGE_BYTES,
    ) -> None:
        if render_dpi <= 0 or max_image_bytes <= 0:
            raise ValueError("vision render limits must be positive")
        self._scale = render_dpi / PDF_POINTS_PER_INCH
        self._max_image_bytes = max_image_bytes

    def render(
        self,
        stream: BinaryIO,
        group: TenderTableGroup,
    ) -> tuple[RenderedTenderTableImage, ...]:
        stream.seek(0)
        source = stream.read()
        if not isinstance(source, bytes) or not source:
            raise ValueError("source PDF must not be empty")
        try:
            document = pdfium.PdfDocument(source)
        except Exception as error:
            raise ValueError("source PDF cannot be rendered") from error
        try:
            rendered = tuple(
                self._render_fragment(document, fragment)
                for fragment in group.fragments
            )
        finally:
            document.close()
        return rendered

    def _render_fragment(self, document, fragment) -> RenderedTenderTableImage:
        page_number = fragment.physical_page_number
        if page_number is None or page_number < 1 or page_number > len(document):
            raise ValueError("table page number is outside source PDF")
        bbox = fragment.block.bbox
        if bbox is None:
            raise ValueError("table bbox is required for vision rendering")
        left, top, right, bottom = (float(value) for value in bbox)
        if (
            min(left, top, right, bottom) < 0
            or max(left, top, right, bottom) > MINERU_BBOX_NORMALIZATION_EDGE
            or right <= left
            or bottom <= top
        ):
            raise ValueError("table bbox is invalid")

        page = document[page_number - 1]
        bitmap = None
        image: Image.Image | None = None
        crop: Image.Image | None = None
        try:
            bitmap = page.render(scale=self._scale)
            image = bitmap.to_pil()
            x0 = left * image.width / MINERU_BBOX_NORMALIZATION_EDGE
            y0 = top * image.height / MINERU_BBOX_NORMALIZATION_EDGE
            x1 = right * image.width / MINERU_BBOX_NORMALIZATION_EDGE
            y1 = bottom * image.height / MINERU_BBOX_NORMALIZATION_EDGE
            padding = max(
                MINIMUM_TABLE_CROP_PADDING_PIXELS,
                int(max(x1 - x0, y1 - y0) * TABLE_CROP_PADDING_RATIO),
            )
            crop_box = (
                max(int(x0) - padding, 0),
                max(int(y0) - padding, 0),
                min(int(x1) + padding, image.width),
                min(int(y1) + padding, image.height),
            )
            crop = image.crop(crop_box)
            destination = BytesIO()
            crop.save(destination, format="PNG", optimize=True)
            content = destination.getvalue()
        finally:
            if crop is not None:
                crop.close()
            if image is not None:
                image.close()
            if bitmap is not None:
                bitmap.close()
            page.close()
        if len(content) > self._max_image_bytes:
            raise ValueError("rendered table image exceeds configured size limit")
        return RenderedTenderTableImage(
            source_block_id=fragment.block.id,
            physical_page_number=page_number,
            source_row_count=len(fragment.grid.rows),
            png_bytes=content,
        )
