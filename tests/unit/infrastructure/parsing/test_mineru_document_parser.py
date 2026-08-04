from __future__ import annotations

import io
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.ori_document import DocumentFormat, OriDocument
from app.infrastructure.parsing.mineru_client import MinerUParseResult
from app.infrastructure.parsing.mineru_document_parser import MinerUDocumentParser


class FakeArtifactStorage:
    def __init__(self, source_document: bytes = b"%PDF-source") -> None:
        self.source_document = source_document
        self.json_objects: dict[str, object] = {}

    async def download_to(self, object_key: str, destination: io.BytesIO) -> None:
        destination.write(self.source_document)

    async def put_json(self, object_key: str, payload: object) -> str:
        self.json_objects[object_key] = payload
        return object_key


class FakeMinerUClient:
    def __init__(self) -> None:
        self.received = b""
        self.received_file_name = ""
        self.received_file_format: DocumentFormat | None = None

    async def parse_document(
        self,
        file_name: str,
        stream: io.BytesIO,
        file_format: DocumentFormat,
    ) -> MinerUParseResult:
        self.received_file_name = file_name
        self.received_file_format = file_format
        self.received = stream.read()
        return MinerUParseResult(
            middle_json={
                "_backend": (
                    "office" if file_format is DocumentFormat.DOCX else "pipeline"
                ),
                "_version_name": "3.4.4",
                "pdf_info": [{"page_idx": 0, "para_blocks": []}],
            },
            content_list=[
                {"type": "text", "text": "ECG-A", "page_idx": 0}
            ],
        )


@pytest.mark.asyncio
async def test_parser_streams_source_and_persists_raw_and_normalized_json() -> None:
    document_id = uuid4()
    document = OriDocument(
        id=document_id,
        file_name="monitor.pdf",
        file_format=DocumentFormat.PDF,
        file_hash="a" * 64,
        version=1,
        upload_date=datetime(2026, 8, 4, tzinfo=UTC),
        page_count=None,
        object_key="ori-documents/source.pdf",
    )
    storage = FakeArtifactStorage()
    client = FakeMinerUClient()
    parser = MinerUDocumentParser(storage=storage, client=client)

    artifacts = await parser.parse(document)

    prefix = f"product-scope/{document_id}/mineru-3.4.4"
    assert client.received == storage.source_document
    assert client.received_file_name == "monitor.pdf"
    assert client.received_file_format is DocumentFormat.PDF
    assert artifacts.middle_json_object_key == f"{prefix}/middle.json"
    assert artifacts.content_list_object_key == f"{prefix}/content_list.json"
    assert artifacts.document_ir_object_key == f"{prefix}/document_ir-v1.0.json"
    assert artifacts.document_ir.page_count == 1
    assert set(storage.json_objects) == {
        artifacts.middle_json_object_key,
        artifacts.content_list_object_key,
        artifacts.document_ir_object_key,
    }
    assert storage.json_objects[artifacts.document_ir_object_key]["document_id"] == str(
        document_id
    )


@pytest.mark.asyncio
async def test_parser_forwards_docx_format_to_mineru() -> None:
    document_id = uuid4()
    document = OriDocument(
        id=document_id,
        file_name="monitor.docx",
        file_format=DocumentFormat.DOCX,
        file_hash="b" * 64,
        version=1,
        upload_date=datetime(2026, 8, 4, tzinfo=UTC),
        page_count=None,
        object_key="ori-documents/source.docx",
    )
    storage = FakeArtifactStorage(source_document=b"PK\x03\x04docx-source")
    client = FakeMinerUClient()
    parser = MinerUDocumentParser(storage=storage, client=client)

    artifacts = await parser.parse(document)

    assert client.received == storage.source_document
    assert client.received_file_name == "monitor.docx"
    assert client.received_file_format is DocumentFormat.DOCX
    assert artifacts.document_ir.parser_backend == "office"
