from __future__ import annotations

import io
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from app.application.classify_product_model_scope import (
    DownloadProductModelScopeResultHandler,
    ProductModelScopeResultNotReadyError,
    RetryProductModelScopeAnalysisHandler,
    RunProductModelScopeAnalysisHandler,
)
from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
)
from app.domain.ori_document import DocumentFormat, OriDocument
from app.domain.product_document_scope import (
    ProductIdentity,
    ProductScopeAnalysis,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)
from app.domain.product_model_scope import (
    ProductModelScopeAnalysis,
    ProductModelScopeAnalysisStatus,
    ScopedDocumentIR,
)


NOW = datetime(2026, 8, 6, tzinfo=UTC)


def _document(document_id: UUID) -> OriDocument:
    return OriDocument(
        id=document_id,
        file_name="M1-M2说明书.pdf",
        file_format=DocumentFormat.PDF,
        file_hash="a" * 64,
        version=1,
        upload_date=NOW,
        page_count=None,
        object_key="ori-documents/aa/source.pdf",
    )


def _document_ir(document_id: UUID) -> DocumentIR:
    return DocumentIR(
        schema_version="2.0",
        document_id=str(document_id),
        parser_name="MinerU",
        parser_version="3.4.4",
        parser_backend="pipeline",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    DocumentBlock(
                        id="text",
                        type=DocumentBlockType.TEXT,
                        text="通用安全说明",
                        source=DocumentBlockSource(
                            artifact="content_list.json",
                            source_pointer="/0",
                            mineru_page_idx=0,
                        ),
                    ),
                ),
            ),
        ),
    )


def _parent(
    document_id: UUID,
    *,
    document_ir_object_key: str | None,
) -> ProductScopeAnalysis:
    return ProductScopeAnalysis(
        id=uuid4(),
        document_id=document_id,
        status=ProductScopeAnalysisStatus.COMPLETED,
        machine_decision=ProductScopeDecision.MULTIPLE,
        final_decision=ProductScopeDecision.MULTIPLE,
        products=(ProductIdentity(model="M1"), ProductIdentity(model="M2")),
        document_ir_object_key=document_ir_object_key,
        version=2,
        created_at=NOW,
        updated_at=NOW,
    )


def _child(parent_id: UUID) -> ProductModelScopeAnalysis:
    return ProductModelScopeAnalysis(
        id=uuid4(),
        product_scope_analysis_id=parent_id,
        status=ProductModelScopeAnalysisStatus.ANALYZING,
        models=("M1", "M2"),
        version=2,
        attempt_count=1,
        created_at=NOW,
        updated_at=NOW,
    )


class FakeDocumentRepository:
    def __init__(self, document: OriDocument) -> None:
        self.document = document
        self.page_count: int | None = None

    async def get_by_id(self, document_id: UUID) -> OriDocument | None:
        return self.document if document_id == self.document.id else None

    async def update_page_count(self, document_id: UUID, page_count: int | None) -> None:
        self.page_count = page_count


class FakeParentRepository:
    def __init__(self, parent: ProductScopeAnalysis) -> None:
        self.parent = parent
        self.saved_artifacts: ParsedDocumentArtifacts | None = None

    async def get_by_id(self, analysis_id: UUID) -> ProductScopeAnalysis | None:
        return self.parent if analysis_id == self.parent.id else None

    async def get_by_document_id(self, document_id: UUID) -> ProductScopeAnalysis | None:
        return self.parent if document_id == self.parent.document_id else None

    async def save_parse_artifacts(
        self,
        analysis_id: UUID,
        artifacts: ParsedDocumentArtifacts,
    ) -> ProductScopeAnalysis:
        self.saved_artifacts = artifacts
        self.parent = self.parent.model_copy(
            update={
                "document_ir_object_key": artifacts.document_ir_object_key,
                "page_count": artifacts.document_ir.page_count,
            }
        )
        return self.parent


class FakeChildRepository:
    def __init__(self, child: ProductModelScopeAnalysis) -> None:
        self.child = child
        self.completed_key: str | None = None

    async def get_by_id(self, analysis_id: UUID) -> ProductModelScopeAnalysis | None:
        return self.child if analysis_id == self.child.id else None

    async def get_by_product_scope_analysis_id(
        self,
        analysis_id: UUID,
    ) -> ProductModelScopeAnalysis | None:
        return self.child if analysis_id == self.child.product_scope_analysis_id else None

    async def complete(
        self,
        analysis_id: UUID,
        result_object_key: str,
    ) -> ProductModelScopeAnalysis:
        self.completed_key = result_object_key
        self.child = self.child.model_copy(
            update={
                "status": ProductModelScopeAnalysisStatus.COMPLETED,
                "result_object_key": result_object_key,
                "version": self.child.version + 1,
            }
        )
        return self.child

    async def retry_failed(self, analysis_id: UUID) -> ProductModelScopeAnalysis:
        self.child = self.child.model_copy(
            update={
                "status": ProductModelScopeAnalysisStatus.QUEUED,
                "error_code": None,
                "version": self.child.version + 1,
            }
        )
        return self.child


class FakeParser:
    def __init__(self, document_ir: DocumentIR) -> None:
        self.document_ir = document_ir
        self.calls = 0

    async def parse(self, document: OriDocument) -> ParsedDocumentArtifacts:
        self.calls += 1
        return ParsedDocumentArtifacts(
            document_ir=self.document_ir,
            middle_json_object_key="middle.json",
            content_list_object_key="content_list.json",
            document_ir_object_key="document_ir.json",
        )


class FakeArtifactStore:
    def __init__(self, document_ir: DocumentIR) -> None:
        self.document_ir = document_ir
        self.loaded_keys: list[str] = []
        self.saved: ScopedDocumentIR | None = None

    async def load_document_ir(self, object_key: str) -> DocumentIR:
        self.loaded_keys.append(object_key)
        return self.document_ir

    async def save_scoped_document(
        self,
        *,
        document_id: UUID,
        attempt_number: int,
        document: ScopedDocumentIR,
    ) -> str:
        self.saved = document
        return f"product-scope/{document_id}/model-scope-1.0/attempt-{attempt_number}/document_ir-model-scope-v1.0.json"

    async def open_result(self, object_key: str) -> io.BytesIO:
        return io.BytesIO(b'{"schema_version":"1.0"}')


class NeverCalledAnalyzer:
    async def judge_heading_scope(self, **kwargs: object) -> object:
        raise AssertionError("generic document has no title")

    async def classify_body_scope(self, **kwargs: object) -> object:
        raise AssertionError("generic document has no concrete model mention")


@pytest.mark.asyncio
async def test_run_reuses_existing_document_ir_and_completes_after_artifact_save() -> None:
    document_id = uuid4()
    document_ir = _document_ir(document_id)
    parent = _parent(document_id, document_ir_object_key="existing-ir.json")
    child = _child(parent.id)
    parser = FakeParser(document_ir)
    artifacts = FakeArtifactStore(document_ir)
    child_repository = FakeChildRepository(child)
    handler = RunProductModelScopeAnalysisHandler(
        FakeDocumentRepository(_document(document_id)),
        FakeParentRepository(parent),
        child_repository,
        parser,
        NeverCalledAnalyzer(),
        artifacts,
    )

    result = await handler.execute(child.id)

    assert result.status is ProductModelScopeAnalysisStatus.COMPLETED
    assert parser.calls == 0
    assert artifacts.loaded_keys == ["existing-ir.json"]
    assert artifacts.saved is not None
    assert child_repository.completed_key == result.result_object_key


@pytest.mark.asyncio
async def test_run_parses_and_saves_parent_artifacts_when_title_multiple_has_no_ir() -> None:
    document_id = uuid4()
    document_ir = _document_ir(document_id)
    parent = _parent(document_id, document_ir_object_key=None)
    child = _child(parent.id)
    parser = FakeParser(document_ir)
    parent_repository = FakeParentRepository(parent)
    document_repository = FakeDocumentRepository(_document(document_id))
    handler = RunProductModelScopeAnalysisHandler(
        document_repository,
        parent_repository,
        FakeChildRepository(child),
        parser,
        NeverCalledAnalyzer(),
        FakeArtifactStore(document_ir),
    )

    await handler.execute(child.id)

    assert parser.calls == 1
    assert parent_repository.saved_artifacts is not None
    assert document_repository.page_count == 1


@pytest.mark.asyncio
async def test_retry_and_download_obey_child_task_status() -> None:
    document_id = uuid4()
    parent = _parent(document_id, document_ir_object_key="ir.json")
    failed = _child(parent.id).model_copy(
        update={
            "status": ProductModelScopeAnalysisStatus.FAILED,
            "error_code": "TimeoutError",
        }
    )
    child_repository = FakeChildRepository(failed)
    retry = RetryProductModelScopeAnalysisHandler(
        FakeParentRepository(parent),
        child_repository,
    )

    queued = await retry.execute(document_id)

    assert queued.status is ProductModelScopeAnalysisStatus.QUEUED
    download = DownloadProductModelScopeResultHandler(
        FakeParentRepository(parent),
        child_repository,
        FakeArtifactStore(_document_ir(document_id)),
    )
    with pytest.raises(ProductModelScopeResultNotReadyError):
        await download.execute(document_id)

    child_repository.child = child_repository.child.model_copy(
        update={
            "status": ProductModelScopeAnalysisStatus.COMPLETED,
            "result_object_key": "result.json",
        }
    )
    stream = await download.execute(document_id)
    assert stream.read() == b'{"schema_version":"1.0"}'
