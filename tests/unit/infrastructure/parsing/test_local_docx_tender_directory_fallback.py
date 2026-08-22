from __future__ import annotations

import io
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from docx import Document

from app.domain.ori_document import DocumentFormat, OriDocument
from app.infrastructure.parsing.local_docx_tender_directory_fallback import (
    LocalDocxTenderDirectoryFallback,
)


class FakeArtifactStorage:
    def __init__(self, source: bytes) -> None:
        self.source = source
        self.downloaded_keys: list[str] = []

    async def download_to(self, object_key: str, destination: io.BytesIO) -> None:
        self.downloaded_keys.append(object_key)
        destination.write(self.source)


def _source_docx() -> bytes:
    document = Document()
    document.add_paragraph("目录")
    document.add_paragraph("第一章 招标公告 …… 1")
    document.add_paragraph("第二章 技术要求 …… 3")
    document.add_paragraph("第一章 招标公告")
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def _source_docx_with_filler(filler_character_count: int) -> bytes:
    document = Document()
    document.add_paragraph("甲" * filler_character_count)
    document.add_paragraph("目录")
    document.add_paragraph("第一章 招标公告 …… 1")
    document.add_paragraph("第二章 技术要求 …… 3")
    document.add_paragraph("第一章 招标公告")
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def _document(file_format: DocumentFormat = DocumentFormat.DOCX) -> OriDocument:
    suffix = ".docx" if file_format is DocumentFormat.DOCX else ".pdf"
    return OriDocument(
        id=uuid4(),
        file_name=f"招标文件{suffix}",
        file_format=file_format,
        file_hash="a" * 64,
        version=1,
        upload_date=datetime(2026, 8, 21, tzinfo=UTC),
        page_count=None,
        object_key=f"bid-documents/source{suffix}",
    )


@pytest.mark.asyncio
async def test_downloads_docx_and_extracts_directory_without_external_service() -> None:
    document = _document()
    storage = FakeArtifactStorage(_source_docx())
    fallback = LocalDocxTenderDirectoryFallback(storage=storage)

    sections = await fallback.extract(document)

    assert storage.downloaded_keys == [document.object_key]
    assert [(section.identifier, section.title) for section in sections] == [
        ("第一章", "招标公告"),
        ("第二章", "技术要求"),
    ]


@pytest.mark.asyncio
async def test_rejects_non_docx_before_downloading_source() -> None:
    storage = FakeArtifactStorage(_source_docx())
    fallback = LocalDocxTenderDirectoryFallback(storage=storage)

    with pytest.raises(ValueError, match="only supports DOCX"):
        await fallback.extract(_document(DocumentFormat.PDF))

    assert storage.downloaded_keys == []


@pytest.mark.asyncio
async def test_accepts_directory_marker_wholly_within_first_3000_characters() -> None:
    document = _document()
    storage = FakeArtifactStorage(_source_docx_with_filler(2_997))
    fallback = LocalDocxTenderDirectoryFallback(storage=storage)

    sections = await fallback.extract(document)

    assert storage.downloaded_keys == [document.object_key]
    assert [section.identifier for section in sections] == ["第一章", "第二章"]


@pytest.mark.asyncio
async def test_rejects_directory_marker_crossing_character_3000() -> None:
    document = _document()
    storage = FakeArtifactStorage(_source_docx_with_filler(2_998))
    fallback = LocalDocxTenderDirectoryFallback(storage=storage)

    sections = await fallback.extract(document)

    assert storage.downloaded_keys == [document.object_key]
    assert sections == ()
