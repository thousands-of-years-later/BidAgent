from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.ori_document import DocumentFormat, OriDocument
from app.infrastructure.parsing.document_parser_router import FormatRoutingDocumentParser


class FakeParser:
    def __init__(self) -> None:
        self.documents: list[OriDocument] = []

    async def parse(self, document: OriDocument) -> ParsedDocumentArtifacts:
        self.documents.append(document)
        raise AssertionError("routing test does not need parser output")


def _document(file_format: DocumentFormat) -> OriDocument:
    extension = ".pdf" if file_format is DocumentFormat.PDF else ".docx"
    return OriDocument(
        id=uuid4(),
        file_name=f"monitor{extension}",
        file_format=file_format,
        file_hash="a" * 64,
        version=1,
        upload_date=datetime(2026, 8, 4, tzinfo=UTC),
        page_count=None,
        object_key=f"ori-documents/source{extension}",
    )


@pytest.mark.asyncio
async def test_router_selects_parser_by_document_format() -> None:
    pdf_parser = FakeParser()
    docx_parser = FakeParser()
    router = FormatRoutingDocumentParser(
        pdf_parser=pdf_parser,
        docx_parser=docx_parser,
    )

    with pytest.raises(AssertionError, match="routing"):
        await router.parse(_document(DocumentFormat.PDF))
    with pytest.raises(AssertionError, match="routing"):
        await router.parse(_document(DocumentFormat.DOCX))

    assert len(pdf_parser.documents) == 1
    assert pdf_parser.documents[0].file_format is DocumentFormat.PDF
    assert len(docx_parser.documents) == 1
    assert docx_parser.documents[0].file_format is DocumentFormat.DOCX
