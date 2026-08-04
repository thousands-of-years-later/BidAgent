from __future__ import annotations

import io

import pytest

from app.infrastructure.storage.minio_storage import MinioObjectStorage
from app.shared.exceptions import ObjectStorageUnavailableError


BUCKET_NAME = "bid-agent-documents"
FILE_HASH = "a" * 64
PDF_CONTENT = b"%PDF-1.7\n"


class FakeMinioClient:
    def __init__(self, bucket_exists: bool = True) -> None:
        self.bucket_exists_result = bucket_exists
        self.made_buckets: list[str] = []
        self.put_calls: list[tuple[str, str, bytes, int, str]] = []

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
        self.put_calls.append(
            (bucket_name, object_key, stream.read(), content_length, content_type)
        )


@pytest.mark.asyncio
async def test_put_pdf_creates_bucket_and_uses_content_addressed_object_key() -> None:
    client = FakeMinioClient(bucket_exists=False)
    storage = MinioObjectStorage(bucket_name=BUCKET_NAME, client=client)

    object_key = await storage.put_pdf(
        stream=io.BytesIO(PDF_CONTENT),
        content_length=len(PDF_CONTENT),
        file_hash=FILE_HASH,
    )

    assert object_key == f"ori-documents/aa/{FILE_HASH}.pdf"
    assert client.made_buckets == [BUCKET_NAME]
    assert client.put_calls == [
        (
            BUCKET_NAME,
            object_key,
            PDF_CONTENT,
            len(PDF_CONTENT),
            "application/pdf",
        )
    ]


@pytest.mark.asyncio
async def test_put_pdf_maps_network_errors_to_storage_unavailable() -> None:
    class UnavailableMinioClient(FakeMinioClient):
        def bucket_exists(self, bucket_name: str) -> bool:
            raise OSError("connection refused")

    storage = MinioObjectStorage(
        bucket_name=BUCKET_NAME,
        client=UnavailableMinioClient(),
    )

    with pytest.raises(ObjectStorageUnavailableError):
        await storage.put_pdf(
            stream=io.BytesIO(PDF_CONTENT),
            content_length=len(PDF_CONTENT),
            file_hash=FILE_HASH,
        )
