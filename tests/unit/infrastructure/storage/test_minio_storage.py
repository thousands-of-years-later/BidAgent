from __future__ import annotations

import io

import pytest

from app.domain.ori_document import DocumentFormat
from app.infrastructure.storage.minio_storage import MinioObjectStorage
from app.shared.exceptions import ObjectStorageUnavailableError


BUCKET_NAME = "bid-agent-documents"
FILE_HASH = "a" * 64
PDF_CONTENT = b"%PDF-1.7\n"
DOCX_CONTENT = b"PK\x03\x04docx-content"


class FakeMinioClient:
    def __init__(self, bucket_exists: bool = True) -> None:
        self.bucket_exists_result = bucket_exists
        self.made_buckets: list[str] = []
        self.put_calls: list[tuple[str, str, bytes, int, str]] = []
        self.objects: dict[str, bytes] = {}

    def bucket_exists(self, bucket_name: str) -> bool:
        return self.bucket_exists_result

    def make_bucket(self, bucket_name: str) -> None:
        self.made_buckets.append(bucket_name)

    def put_object(
        self,
        bucket_name: str,
        object_key: str,
        stream: io.BytesIO,
        content_length: int,
        content_type: str,
    ) -> None:
        content = stream.read()
        self.put_calls.append((bucket_name, object_key, content, content_length, content_type))
        self.objects[object_key] = content

    def get_object(self, bucket_name: str, object_key: str) -> object:
        content = self.objects[object_key]

        class Response:
            def stream(self, amt: int) -> object:
                for offset in range(0, len(content), amt):
                    yield content[offset : offset + amt]

            def close(self) -> None:
                return None

            def release_conn(self) -> None:
                return None

        return Response()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "file_format", "file_extension", "media_type"),
    [
        (PDF_CONTENT, DocumentFormat.PDF, ".pdf", "application/pdf"),
        (
            DOCX_CONTENT,
            DocumentFormat.DOCX,
            ".docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    ],
)
async def test_put_document_creates_bucket_and_uses_format_aware_object_key(
    content: bytes,
    file_format: DocumentFormat,
    file_extension: str,
    media_type: str,
) -> None:
    client = FakeMinioClient(bucket_exists=False)
    storage = MinioObjectStorage(bucket_name=BUCKET_NAME, client=client)

    object_key = await storage.put_document(
        stream=io.BytesIO(content),
        content_length=len(content),
        file_hash=FILE_HASH,
        file_format=file_format,
    )

    assert object_key == f"ori-documents/aa/{FILE_HASH}{file_extension}"
    assert client.made_buckets == [BUCKET_NAME]
    assert client.put_calls == [
        (
            BUCKET_NAME,
            object_key,
            content,
            len(content),
            media_type,
        )
    ]


@pytest.mark.asyncio
async def test_put_document_maps_network_errors_to_storage_unavailable() -> None:
    class UnavailableMinioClient(FakeMinioClient):
        def bucket_exists(self, bucket_name: str) -> bool:
            raise OSError("connection refused")

    storage = MinioObjectStorage(
        bucket_name=BUCKET_NAME,
        client=UnavailableMinioClient(),
    )

    with pytest.raises(ObjectStorageUnavailableError):
        await storage.put_document(
            stream=io.BytesIO(PDF_CONTENT),
            content_length=len(PDF_CONTENT),
            file_hash=FILE_HASH,
            file_format=DocumentFormat.PDF,
        )


@pytest.mark.asyncio
async def test_put_document_uses_explicit_bid_document_prefix() -> None:
    client = FakeMinioClient()
    storage = MinioObjectStorage(bucket_name=BUCKET_NAME, client=client)

    object_key = await storage.put_document(
        stream=io.BytesIO(PDF_CONTENT),
        content_length=len(PDF_CONTENT),
        file_hash=FILE_HASH,
        file_format=DocumentFormat.PDF,
        object_key_prefix="bid-documents",
    )

    assert object_key == f"bid-documents/aa/{FILE_HASH}.pdf"
    assert client.put_calls[0][1] == object_key


@pytest.mark.asyncio
async def test_json_artifact_round_trip_uses_explicit_content_type() -> None:
    client = FakeMinioClient()
    storage = MinioObjectStorage(bucket_name=BUCKET_NAME, client=client)
    destination = io.BytesIO()

    object_key = await storage.put_json(
        "product-scope/doc/document_ir.json",
        {"schema_version": "1.0", "text": "中文"},
    )
    await storage.download_to(object_key, destination)

    assert object_key == "product-scope/doc/document_ir.json"
    assert destination.getvalue().decode("utf-8") == (
        '{"schema_version":"1.0","text":"中文"}'
    )
    assert client.put_calls[-1][-1] == "application/json"
