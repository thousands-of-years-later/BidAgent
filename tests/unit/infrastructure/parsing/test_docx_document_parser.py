from __future__ import annotations

import io
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from docx import Document
from docx.enum.section import WD_SECTION

from app.domain.document_ir import DocumentPaginationKind
from app.domain.ori_document import DocumentFormat, OriDocument
from app.infrastructure.parsing.docx_document_parser import DocxDocumentParser


class FakeArtifactStorage:
    def __init__(self, source: bytes) -> None:
        self.source = source
        self.objects: dict[str, object] = {}

    async def download_to(self, object_key: str, destination: io.BytesIO) -> None:
        destination.write(self.source)

    async def put_json(self, object_key: str, payload: object) -> str:
        self.objects[object_key] = payload
        return object_key


def _docx_with_continuous_sections() -> bytes:
    document = Document()
    document.add_heading("第一章", level=1)
    document.add_paragraph("型号 IM50")
    document.add_section(WD_SECTION.CONTINUOUS)
    document.add_heading("第二章", level=1)
    document.add_paragraph("型号 IM70")
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


@pytest.mark.asyncio
async def test_parser_uses_structural_units_without_persisting_fake_page_count() -> None:
    document_id = uuid4()
    document = OriDocument(
        id=document_id,
        file_name="monitor.docx",
        file_format=DocumentFormat.DOCX,
        file_hash="a" * 64,
        version=1,
        upload_date=datetime(2026, 8, 4, tzinfo=UTC),
        page_count=None,
        object_key="ori-documents/source.docx",
    )
    storage = FakeArtifactStorage(_docx_with_continuous_sections())

    artifacts = await DocxDocumentParser(storage=storage).parse(document)

    assert artifacts.document_ir.pagination_kind is DocumentPaginationKind.STRUCTURAL
    assert artifacts.document_ir.page_count is None
    assert artifacts.middle_json_object_key is None
    assert artifacts.content_list_object_key is None
    assert artifacts.document_ir.parser_name == "python-docx"
    assert artifacts.document_ir.parser_version == "1.1"
    assert artifacts.document_ir_object_key == (
        f"product-scope/{document_id}/docx-ooxml-1.1/document_ir-v2.0.json"
    )
    assert len(artifacts.document_ir.pages) == 2
    assert artifacts.document_ir.pages[0].physical_page_number is None
