from __future__ import annotations

import hashlib
import json
from typing import BinaryIO
from uuid import uuid4

import pytest

from app.domain.document_ir import DocumentIR, DocumentPage
from app.domain.product_model_scope import ScopedDocumentIR
from app.infrastructure.storage.product_model_scope_artifact_store import (
    MinioProductModelScopeArtifactStore,
)


def _document_ir() -> DocumentIR:
    return DocumentIR(
        schema_version="2.0",
        document_id="document-1",
        parser_name="MinerU",
        parser_version="3.4.4",
        parser_backend="pipeline",
        pages=(DocumentPage(document_order=1, physical_page_number=1, blocks=()),),
    )


def _scoped_document_ir() -> ScopedDocumentIR:
    return ScopedDocumentIR(
        schema_version="1.0",
        source_document_ir_schema_version="2.0",
        document_id="document-1",
        parser_name="MinerU",
        parser_version="3.4.4",
        parser_backend="pipeline",
        pagination_kind="PHYSICAL",
        models=("M1", "M2"),
        pages=(),
    )


class FakeObjectStorage:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.saved_key: str | None = None
        self.saved_payload: object | None = None

    async def download_to(self, object_key: str, destination: BinaryIO) -> None:
        destination.write(self.payload)
        destination.seek(0)

    async def put_json(self, object_key: str, payload: object) -> str:
        self.saved_key = object_key
        self.saved_payload = payload
        return object_key


@pytest.mark.asyncio
async def test_artifact_store_loads_ir_and_saves_attempt_scoped_result() -> None:
    raw_ir = json.dumps(_document_ir().model_dump(mode="json")).encode("utf-8")
    storage = FakeObjectStorage(raw_ir)
    artifact_store = MinioProductModelScopeArtifactStore(storage=storage)

    loaded = await artifact_store.load_document_ir("source-ir.json")
    document_id = uuid4()
    key = await artifact_store.save_scoped_document(
        document_id=document_id,
        attempt_number=2,
        document=_scoped_document_ir(),
    )

    assert loaded.schema_version == "2.0"
    assert key == (
        f"product-scope/{document_id}/model-scope-1.0/attempt-2/"
        "document_ir-model-scope-v1.0.json"
    )
    assert storage.saved_payload == _scoped_document_ir().model_dump(mode="json")


@pytest.mark.asyncio
async def test_artifact_store_loads_scoped_ir_with_actual_byte_hash() -> None:
    raw = json.dumps(
        _scoped_document_ir().model_dump(mode="json"),
        ensure_ascii=False,
    ).encode("utf-8")
    artifact_store = MinioProductModelScopeArtifactStore(
        storage=FakeObjectStorage(raw)
    )

    loaded = await artifact_store.load_scoped_document("scoped.json")

    assert loaded.document == _scoped_document_ir()
    assert loaded.source_hash == hashlib.sha256(raw).hexdigest()


@pytest.mark.asyncio
async def test_artifact_store_rejects_invalid_or_oversized_downloads() -> None:
    invalid_store = MinioProductModelScopeArtifactStore(
        storage=FakeObjectStorage(b"not-json"),
        max_artifact_bytes=100,
    )
    with pytest.raises(ValueError, match="valid JSON"):
        await invalid_store.load_document_ir("invalid.json")

    oversized_store = MinioProductModelScopeArtifactStore(
        storage=FakeObjectStorage(b"x" * 11),
        max_artifact_bytes=10,
    )
    with pytest.raises(ValueError, match="size limit"):
        await oversized_store.open_result("large.json")

    invalid_scoped = MinioProductModelScopeArtifactStore(
        storage=FakeObjectStorage(b'{"schema_version":"wrong"}'),
    )
    with pytest.raises(ValueError, match="ScopedDocumentIR"):
        await invalid_scoped.load_scoped_document("invalid-scoped.json")
