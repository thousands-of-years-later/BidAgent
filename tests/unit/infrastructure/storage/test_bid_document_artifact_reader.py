from __future__ import annotations

import json

import pytest

from app.infrastructure.storage.bid_document_artifact_reader import (
    MinioBidDocumentArtifactReader,
)


class _Storage:
    def __init__(self, content: bytes) -> None:
        self._content = content

    async def download_to(self, object_key, destination):
        destination.write(self._content)


@pytest.mark.asyncio
async def test_reader_streams_and_validates_document_ir() -> None:
    payload = {
        "schema_version": "2.0",
        "document_id": "doc",
        "parser_name": "test",
        "parser_version": "1",
        "parser_backend": "test",
        "pages": [],
    }
    reader = MinioBidDocumentArtifactReader(
        storage=_Storage(json.dumps(payload).encode("utf-8")),
        spooled_memory_bytes=8,
        max_artifact_bytes=1024,
    )

    document = await reader.load_document_ir("ir.json")

    assert document.document_id == "doc"


@pytest.mark.asyncio
async def test_reader_rejects_oversized_artifact_during_download() -> None:
    reader = MinioBidDocumentArtifactReader(
        storage=_Storage(b"x" * 11),
        spooled_memory_bytes=4,
        max_artifact_bytes=10,
    )

    with pytest.raises(ValueError, match="size limit"):
        await reader.open_source("source.docx")
