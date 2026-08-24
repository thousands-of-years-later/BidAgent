from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from app.agents.bid_device_library_output_schemas import (
    AtomicFactOutput,
    DeviceLineIdentificationOutput,
    DeviceLineResult,
    SegmentFactExtractionOutput,
)
from app.application.extract_bid_device_library import BidDeviceLibraryExecutionError
from app.application.extract_device_parameter_library import (
    REVIEW_MULTIPLE_DEVICES_IN_TITLE,
    RunDeviceParameterLibraryExtractionHandler,
)
from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.bid_device_library import (
    BidDeviceFactKind,
    BidDeviceFactStatus,
    BidDeviceLibraryExtraction,
    BidDeviceLibraryFailureStage,
    BidDeviceLibraryStatus,
)
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
)
from app.domain.ori_document import DocumentFormat


NOW = datetime(2026, 8, 24, 8, 0, tzinfo=UTC)
DOCUMENT_ID = uuid4()
EXTRACTION_ID = uuid4()
WORKER_ID = "device-parameter-worker-test"
GENERATION = 2


def _block(block_id: str, block_type: DocumentBlockType, text: str) -> DocumentBlock:
    return DocumentBlock(
        id=block_id,
        type=block_type,
        text=text,
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer=f"/{block_id}",
        ),
    )


def _document(*blocks: DocumentBlock) -> DocumentIR:
    return DocumentIR(
        schema_version="2.0",
        document_id=str(DOCUMENT_ID),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=blocks,
            ),
        ),
    )


def _source_id_with_text(items, expected_text: str) -> str:
    return next(item.source_id for item in items if item.text == expected_text)


class FakeDocumentRepository:
    def __init__(self) -> None:
        self.document = BidDocument(
            id=DOCUMENT_ID,
            file_name="设备参数.pdf",
            file_format=DocumentFormat.PDF,
            file_hash="a" * 64,
            version=1,
            upload_date=NOW,
            page_count=None,
            object_key="bid-documents/parameter.pdf",
            document_type=BidDocumentType.DEVICE_PARAMETER_DOCUMENT,
        )
        self.page_counts: list[int | None] = []

    async def get_by_id(self, document_id: UUID):
        return self.document if document_id == DOCUMENT_ID else None

    async def update_page_count(self, document_id: UUID, page_count: int | None):
        assert document_id == DOCUMENT_ID
        self.page_counts.append(page_count)
        return self.document


class FakeLibraryRepository:
    def __init__(self, *, artifact_key: str | None = None) -> None:
        self.extraction = BidDeviceLibraryExtraction(
            id=EXTRACTION_ID,
            document_id=DOCUMENT_ID,
            status=BidDeviceLibraryStatus.EXTRACTING,
            document_ir_object_key=artifact_key,
            version=2,
            generation=GENERATION,
            attempt_count=1,
            lease_owner=WORKER_ID,
            lease_until=datetime(2026, 8, 24, 9, 0, tzinfo=UTC),
            created_at=NOW,
            updated_at=NOW,
        )
        self.saved_artifacts: list[ParsedDocumentArtifacts] = []
        self.final_payload = None

    async def get_by_id(self, extraction_id: UUID):
        return self.extraction if extraction_id == EXTRACTION_ID else None

    async def save_parse_artifacts(
        self,
        extraction_id,
        worker_id,
        generation,
        artifacts,
    ):
        assert (extraction_id, worker_id, generation) == (
            EXTRACTION_ID,
            WORKER_ID,
            GENERATION,
        )
        self.saved_artifacts.append(artifacts)
        self.extraction = self.extraction.model_copy(
            update={"document_ir_object_key": artifacts.document_ir_object_key}
        )
        return self.extraction

    async def finalize(self, extraction_id, worker_id, generation, **payload):
        self.final_payload = payload
        return self.extraction.model_copy(
            update={
                "status": payload["status"],
                "extraction_path": payload["extraction_path"],
                "lease_owner": None,
                "lease_until": None,
                "review_issues": payload["review_issues"],
            }
        )

    async def require_human_review(self, extraction_id, worker_id, generation, **payload):
        return await self.finalize(
            extraction_id,
            worker_id,
            generation,
            status=BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
            **payload,
        )


class FakeParser:
    def __init__(self, document: DocumentIR, *, error: Exception | None = None) -> None:
        self.document = document
        self.error = error
        self.calls = 0

    async def parse(self, document):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return ParsedDocumentArtifacts(
            document_ir=self.document,
            middle_json_object_key="parameter/middle.json",
            content_list_object_key="parameter/content_list.json",
            document_ir_object_key="parameter/document_ir-v2.0.json",
        )


class FakeArtifactReader:
    def __init__(self, document: DocumentIR) -> None:
        self.document = document
        self.loaded_keys: list[str] = []

    async def load_document_ir(self, object_key: str):
        self.loaded_keys.append(object_key)
        return self.document


class FakeLLM:
    model_name = "device-parameter-test-model"

    def __init__(self, title_names: dict[str, tuple[str, ...]]) -> None:
        self.title_names = title_names
        self.text_batches = []
        self.table_grids = []

    async def identify_device_parameter_titles(self, titles):
        return DeviceLineIdentificationOutput(
            lines=tuple(
                DeviceLineResult(
                    line_id=title.line_id,
                    device_names=self.title_names.get(title.line_id, ()),
                )
                for title in titles
            )
        )

    async def extract_segment_facts(self, device_name, items):
        self.text_batches.append((device_name, items))
        facts = []
        for text, key, value in (
            ("用途：临床监护", "用途", "临床监护"),
            ("重量：6kg", "重量", "6kg"),
        ):
            if any(item.text == text for item in items):
                facts.append(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text=key,
                        value_text=value,
                        source_ids=(_source_id_with_text(items, text),),
                    )
                )
        return SegmentFactExtractionOutput(facts=tuple(facts))

    async def extract_table_facts(self, device_name, grid):
        self.table_grids.append((device_name, grid))
        key_cell = next(cell for row in grid.rows for cell in row if cell.text == "重量")
        value_cell = next(cell for row in grid.rows for cell in row if cell.text == "5kg")
        return SegmentFactExtractionOutput(
            facts=(
                AtomicFactOutput(
                    kind=BidDeviceFactKind.KEY_VALUE,
                    key_text="重量",
                    value_text="5kg",
                    source_ids=(key_cell.cell_id, value_cell.cell_id),
                ),
            )
        )


def _handler(document, library, parser, reader, llm):
    return RunDeviceParameterLibraryExtractionHandler(
        document_repository=FakeDocumentRepository(),
        library_repository=library,
        parser=parser,
        artifact_reader=reader,
        llm=llm,
        prompt_batch_characters=40_000,
    )


@pytest.mark.asyncio
async def test_extracts_text_and_markdown_table_facts_and_marks_duplicate_conflict() -> None:
    document = _document(
        _block("title-1", DocumentBlockType.TITLE, "监护仪"),
        _block("text-1", DocumentBlockType.TEXT, "用途：临床监护"),
        _block(
            "table-1",
            DocumentBlockType.TABLE,
            "| 参数 | 值 |\n| --- | --- |\n| 重量 | 5kg |",
        ),
        _block("title-2", DocumentBlockType.TITLE, "监护仪技术要求"),
        _block("text-2", DocumentBlockType.TEXT, "重量：6kg"),
    )
    library = FakeLibraryRepository()
    parser = FakeParser(document)
    llm = FakeLLM(
        {"title-1:title": ("监护仪",), "title-2:title": ("监护仪",)}
    )

    result = await _handler(
        document,
        library,
        parser,
        FakeArtifactReader(document),
        llm,
    ).execute(EXTRACTION_ID, worker_id=WORKER_ID, generation=GENERATION)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert parser.calls == 1
    assert len(library.saved_artifacts) == 1
    devices = library.final_payload["devices"]
    assert len(devices) == 1
    assert devices[0].device.name == "监护仪"
    facts = devices[0].facts
    assert [(fact.key_text, fact.value_text) for fact in facts] == [
        ("用途", "临床监护"),
        ("重量", "5kg"),
        ("重量", "6kg"),
    ]
    assert [fact.fact_status for fact in facts] == [
        BidDeviceFactStatus.CONFIRMED,
        BidDeviceFactStatus.CONFLICT,
        BidDeviceFactStatus.CONFLICT,
    ]
    table_fact = facts[1]
    assert {ref.table_column for ref in table_fact.source_refs} == {0, 1}
    assert all(ref.physical_page_number == 1 for ref in table_fact.source_refs)


@pytest.mark.asyncio
async def test_ambiguous_title_blocks_its_content_and_publishes_certain_device() -> None:
    document = _document(
        _block("title-1", DocumentBlockType.TITLE, "监护仪"),
        _block("text-1", DocumentBlockType.TEXT, "用途：临床监护"),
        _block("ambiguous", DocumentBlockType.TITLE, "监护仪和呼吸机"),
        _block("blocked", DocumentBlockType.TEXT, "重量：6kg"),
    )
    library = FakeLibraryRepository()
    llm = FakeLLM(
        {
            "title-1:title": ("监护仪",),
            "ambiguous:title": ("监护仪", "呼吸机"),
        }
    )

    result = await _handler(
        document,
        library,
        FakeParser(document),
        FakeArtifactReader(document),
        llm,
    ).execute(EXTRACTION_ID, worker_id=WORKER_ID, generation=GENERATION)

    assert result.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
    assert REVIEW_MULTIPLE_DEVICES_IN_TITLE in result.review_issues
    assert len(library.final_payload["devices"]) == 1
    sent_text = [item.text for _, batch in llm.text_batches for item in batch]
    assert "重量：6kg" not in sent_text


@pytest.mark.asyncio
async def test_existing_document_ir_is_reused_without_reparsing() -> None:
    document = _document(
        _block("title-1", DocumentBlockType.TITLE, "监护仪"),
        _block("text-1", DocumentBlockType.TEXT, "用途：临床监护"),
    )
    library = FakeLibraryRepository(artifact_key="existing/document_ir-v2.0.json")
    parser = FakeParser(document)
    reader = FakeArtifactReader(document)

    await _handler(
        document,
        library,
        parser,
        reader,
        FakeLLM({"title-1:title": ("监护仪",)}),
    ).execute(EXTRACTION_ID, worker_id=WORKER_ID, generation=GENERATION)

    assert parser.calls == 0
    assert library.saved_artifacts == []
    assert reader.loaded_keys == ["existing/document_ir-v2.0.json"]


@pytest.mark.asyncio
async def test_parser_failure_is_classified_without_calling_llm() -> None:
    document = _document()
    library = FakeLibraryRepository()

    with pytest.raises(BidDeviceLibraryExecutionError) as captured:
        await _handler(
            document,
            library,
            FakeParser(document, error=RuntimeError("mineru failed")),
            FakeArtifactReader(document),
            FakeLLM({}),
        ).execute(EXTRACTION_ID, worker_id=WORKER_ID, generation=GENERATION)

    assert captured.value.stage is BidDeviceLibraryFailureStage.PARSER
    assert captured.value.error_code == "RuntimeError"
