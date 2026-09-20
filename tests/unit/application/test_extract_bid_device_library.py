from __future__ import annotations

from datetime import UTC, datetime
from dataclasses import replace
from io import BytesIO
from uuid import UUID, uuid4

import pytest

from app.agents.bid_device_library_output_schemas import (
    AtomicFactOutput,
    CrossReferenceVerdict,
    DeviceLineIdentificationOutput,
    DeviceLineResult,
    SegmentFactExtractionOutput,
    TableCrossReferenceOutput,
    TableDeviceCellIdentificationOutput,
    TableDeviceCellResult,
    TableDeviceNameExtractionOutput,
    TableDeviceNameOutput,
    TableHeaderAssessmentOutput,
    TableParameterVerdict,
)
from app.agents.bid_table_vision_output_schemas import (
    VisionTableDeviceName,
    VisionTableDeviceNameOutput,
    VisionTableFact,
    VisionTableParameterDevice,
    VisionTableParameterOutput,
)
from app.application.ports.bid_table_vision import TableVisualRenderError, VisualTableImage
from app.application.extract_bid_device_library import (
    BidDeviceLibraryExecutionError,
    RunBidDeviceLibraryExtractionHandler,
)
from app.application.ports.bid_device_extraction_observer import (
    BidDeviceExtractionBranch,
    BidDeviceExtractionStage,
    BidDeviceExtractionStageEvent,
)
from app.application.ports.bid_device_library_llm import (
    BidDeviceLLMOutputTruncatedError,
)
from app.application.ports.bid_device_library_repository import TenderDeviceBundle
from app.domain.bid_device_library import (
    BidDeviceFactKind,
    BidDeviceLibraryExtraction,
    BidDeviceLibraryFailureStage,
    BidDeviceLibraryStatus,
)
from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.bid_document_section import (
    BidDocumentSectionAnalysis,
    BidDocumentSectionAnalysisStatus,
    TenderTopLevelSection,
)
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
    TableLayoutKind,
)
from app.domain.ori_document import DocumentFormat
from app.infrastructure.parsing.tender_typography import TenderTypographyResult
from app.infrastructure.parsing.docx_to_pdf_converter import DocxTableConversionError


def _block(
    block_id: str,
    kind: DocumentBlockType,
    text: str,
    *,
    artifact: str = "content.json",
    source_pointer: str | None = None,
) -> DocumentBlock:
    return DocumentBlock(
        id=block_id,
        type=kind,
        text=text,
        table_layout=(TableLayoutKind.SIMPLE if kind is DocumentBlockType.TABLE else None),
        source=DocumentBlockSource(
            artifact=artifact,
            source_pointer=source_pointer or f"/{block_id}",
        ),
    )


def _fixture() -> tuple[BidDeviceLibraryExtraction, BidDocumentSectionAnalysis, BidDocument, DocumentIR]:
    now = datetime.now(UTC)
    document_id = uuid4()
    section_id = uuid4()
    extraction = BidDeviceLibraryExtraction(
        id=uuid4(),
        document_id=document_id,
        status=BidDeviceLibraryStatus.EXTRACTING,
        version=1,
        generation=1,
        attempt_count=1,
        lease_owner="worker",
        lease_until=now,
        created_at=now,
        updated_at=now,
    )
    section = BidDocumentSectionAnalysis(
        id=section_id,
        document_id=document_id,
        status=BidDocumentSectionAnalysisStatus.COMPLETED,
        selected_section_identifier="第三章",
        candidates=(TenderTopLevelSection(identifier="第三章", title="技术要求", source_block_id="start"),),
        document_ir_object_key="ir.json",
        version=1,
        attempt_count=1,
        created_at=now,
        updated_at=now,
    )
    document = BidDocument(
        id=document_id,
        file_name="tender.docx",
        file_format=DocumentFormat.DOCX,
        file_hash="a" * 64,
        version=1,
        upload_date=now,
        page_count=None,
        object_key="source.docx",
        document_type=BidDocumentType.TENDER_DOCUMENT,
    )
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document_id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("device", DocumentBlockType.TITLE, "监护仪"),
                    _block("fact", DocumentBlockType.TEXT, "用途：临床监护"),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )
    return extraction, section, document, ir


class _SingleRepository:
    def __init__(self, value: object) -> None:
        self.value = value

    async def get_by_id(self, value_id: UUID):
        return self.value if self.value.id == value_id else None

    async def get_by_document_id(self, document_id: UUID):
        return self.value if self.value.document_id == document_id else None


class _ArtifactReader:
    def __init__(self, document: DocumentIR) -> None:
        self.document = document
        self.source_opened = False

    async def load_document_ir(self, object_key: str) -> DocumentIR:
        return self.document

    async def open_source(self, object_key: str) -> BytesIO:
        self.source_opened = True
        return BytesIO(b"source")


class _Typography:
    def extract(self, stream, document, file_format):
        return TenderTypographyResult()


class _StageObserver:
    """收集不含正文的应用阶段事件，供单元测试验证真实编排顺序。"""

    def __init__(self) -> None:
        self.events: list[BidDeviceExtractionStageEvent] = []

    def observe(self, event: BidDeviceExtractionStageEvent) -> None:
        self.events.append(event)


class _LibraryRepository:
    def __init__(self, extraction: BidDeviceLibraryExtraction) -> None:
        self.extraction = extraction
        self.finalized: tuple[BidDeviceLibraryStatus, tuple[TenderDeviceBundle, ...], tuple[str, ...]] | None = None
        self.vision_model_name: str | None = None

    async def get_by_id(self, extraction_id: UUID):
        return self.extraction

    async def finalize(self, extraction_id, worker_id, generation, *, status, extraction_path, model_name, vision_model_name=None, prompt_versions, review_issues, devices):
        self.finalized = (status, devices, review_issues)
        self.vision_model_name = vision_model_name
        return self.extraction.model_copy(
            update={
                "status": status,
                "extraction_path": extraction_path,
                "review_issues": review_issues,
                "lease_owner": None,
                "lease_until": None,
            }
        )

    async def require_human_review(self, extraction_id, worker_id, generation, **kwargs):
        return await self.finalize(
            extraction_id,
            worker_id,
            generation,
            status=BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
            **kwargs,
        )


class _LLM:
    model_name = "model"

    async def identify_device_lines(self, lines):
        return DeviceLineIdentificationOutput(
            lines=tuple(
                DeviceLineResult(
                    line_id=line.line_id,
                    device_names=(("监护仪",) if line.text == "监护仪" else ()),
                )
                for line in lines
            )
        )

    async def extract_segment_facts(self, device_name, items):
        source = next(item for item in items if "用途" in item.text)
        return SegmentFactExtractionOutput(
            facts=(
                AtomicFactOutput(
                    kind=BidDeviceFactKind.KEY_VALUE,
                    key_text="用途",
                    value_text="临床监护",
                    source_ids=(source.source_id,),
                ),
            )
        )

    async def classify_table_header(self, grid):
        return TableHeaderAssessmentOutput(verdict=TableParameterVerdict.DOES_NOT_CONTAIN)

    async def detect_cross_reference(self, cells):
        return TableCrossReferenceOutput(verdict=CrossReferenceVerdict.NO_REFERENCE)

    async def identify_table_device_names(self, grid):
        return TableDeviceNameExtractionOutput()

    async def identify_table_device_name_cells(self, cells):
        return TableDeviceCellIdentificationOutput(
            cells=tuple(
                TableDeviceCellResult(cell_id=cell.cell_id, device_names=())
                for cell in cells
            )
        )

    async def extract_table_facts(self, device_name, grid):
        return SegmentFactExtractionOutput()


class _Vision:
    model_name = "vision-model"

    def __init__(self, output: VisionTableDeviceNameOutput | None = None) -> None:
        self.output = output or VisionTableDeviceNameOutput()
        self.called = False

    async def identify_device_names(self, pdf_stream, table_group):
        self.called = True
        return self.output


class _VisualPreparer:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def prepare(self, source_stream, located, file_format):
        self.calls.append(located.block.id)
        return (
            VisualTableImage(
                source_block_id=located.block.id,
                rendered_page_number=1,
                original_page_number=located.physical_page_number,
                png_bytes=b"image",
            ),
        )


class _ParameterVision(_Vision):
    def __init__(self) -> None:
        super().__init__()
        self.known_names: list[str | None] = []

    async def extract_parameters(self, images, *, known_device_name=None):
        self.called = True
        self.known_names.append(known_device_name)
        return VisionTableParameterOutput(
            devices=(
                VisionTableParameterDevice(
                    device_name=known_device_name or "监护仪",
                    facts=(
                        VisionTableFact(
                            kind=BidDeviceFactKind.KEY_VALUE,
                            key_text="采样率",
                            value_text="1000Hz",
                            source_block_id=images[0].source_block_id,
                            rendered_page_number=images[0].rendered_page_number,
                            evidence_text="采样率 1000Hz",
                        ),
                    ),
                ),
            )
        )


@pytest.mark.asyncio
async def test_complex_docx_table_uses_isolated_visual_parameters_in_heading_path() -> None:
    extraction, section, document, _ = _fixture()
    complex_table = _block(
        "complex-table",
        DocumentBlockType.TABLE,
        "| 设备 | 参数 |\n| 监护仪 | 采样率 1000Hz |",
        artifact="word/document.xml",
        source_pointer="/w:document[1]/w:body[1]/w:tbl[1]",
    ).model_copy(update={"table_layout": TableLayoutKind.COMPLEX})
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("device", DocumentBlockType.TITLE, "监护仪"),
                    complex_table,
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )
    repository = _LibraryRepository(extraction)
    preparer = _VisualPreparer()
    vision = _ParameterVision()

    class _VisualHeadingLLM(_LLM):
        async def extract_segment_facts(self, device_name, items):
            return SegmentFactExtractionOutput()

    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_VisualHeadingLLM(),
        vision=vision,
        visual_image_preparer=preparer,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert preparer.calls == ["complex-table"]
    assert vision.known_names == ["监护仪"]
    assert repository.finalized is not None
    fact = repository.finalized[1][0].facts[0]
    assert fact.fact_text == "采样率：1000Hz"
    assert fact.source_refs[0].source_pointer == complex_table.source.source_pointer
    assert repository.vision_model_name == "vision-model"


@pytest.mark.asyncio
async def test_complex_pdf_table_uses_visual_parameters_without_grid_parser() -> None:
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    complex_table = _block(
        "complex-table", DocumentBlockType.TABLE, '<table><tr><td colspan="2">监护仪</td></tr></table>'
    )
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    complex_table,
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _NoNamesLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(DeviceLineResult(line_id=line.line_id, device_names=()) for line in lines)
            )

        async def classify_table_header(self, grid):
            raise AssertionError("复杂表格不应先依赖文本网格表头")

    repository = _LibraryRepository(extraction)
    preparer = _VisualPreparer()
    vision = _ParameterVision()
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_NoNamesLLM(),
        vision=vision,
        visual_image_preparer=preparer,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert preparer.calls == ["complex-table"]
    assert vision.known_names == [None]
    assert repository.finalized is not None
    assert repository.finalized[1][0].device.name == "监护仪"
    assert repository.finalized[1][0].facts[0].fact_text == "采样率：1000Hz"


@pytest.mark.asyncio
async def test_docx_visual_converter_failure_is_technical_vision_failure() -> None:
    extraction, section, document, _ = _fixture()
    complex_table = _block(
        "complex-table", DocumentBlockType.TABLE, "| 设备 | 参数 |"
    ).model_copy(update={"table_layout": TableLayoutKind.COMPLEX})
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    complex_table,
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _NoNamesLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(DeviceLineResult(line_id=line.line_id, device_names=()) for line in lines)
            )

    class _FailingPreparer:
        async def prepare(self, source_stream, located, file_format):
            raise DocxTableConversionError("converter unavailable")

    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=_LibraryRepository(extraction),
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_NoNamesLLM(),
        vision=_ParameterVision(),
        visual_image_preparer=_FailingPreparer(),
    )

    with pytest.raises(BidDeviceLibraryExecutionError) as captured:
        await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert captured.value.stage is BidDeviceLibraryFailureStage.VISION
    assert captured.value.error_code == "DOCX_TABLE_CONVERSION_FAILED"


@pytest.mark.asyncio
async def test_visual_pdf_render_failure_is_technical_vision_failure() -> None:
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    table = _block("complex-table", DocumentBlockType.TABLE, "")
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    table,
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _NoNamesLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(DeviceLineResult(line_id=line.line_id, device_names=()) for line in lines)
            )

    class _FailingPreparer:
        async def prepare(self, source_stream, located, file_format):
            raise TableVisualRenderError("source PDF cannot be rendered")

    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=_LibraryRepository(extraction),
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_NoNamesLLM(),
        vision=_ParameterVision(),
        visual_image_preparer=_FailingPreparer(),
    )

    with pytest.raises(BidDeviceLibraryExecutionError) as captured:
        await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert captured.value.stage is BidDeviceLibraryFailureStage.VISION
    assert captured.value.error_code == "TABLE_VISUAL_RENDER_FAILED"


@pytest.mark.asyncio
async def test_complex_annex_table_uses_visual_parameters_with_caption_device() -> None:
    extraction, section, document, _ = _fixture()
    table = _block(
        "annex-table", DocumentBlockType.TABLE, "| 设备 | 参数 |"
    ).model_copy(update={"table_layout": TableLayoutKind.COMPLEX})
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("annex", DocumentBlockType.TEXT, "附表1：监护仪"),
                    table,
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _AnnexLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(
                        line_id=line.line_id,
                        device_names=("监护仪",) if line.line_id == "annex:0" else (),
                    )
                    for line in lines
                )
            )

        async def extract_table_facts(self, device_name, grid):
            raise AssertionError("复杂附表不得进入文本网格提取")

    preparer = _VisualPreparer()
    vision = _ParameterVision()
    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_AnnexLLM(),
        vision=vision,
        visual_image_preparer=preparer,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert preparer.calls == ["annex-table"]
    assert vision.known_names == ["监护仪"]
    assert repository.finalized is not None
    assert repository.finalized[1][0].facts[0].fact_text == "采样率：1000Hz"


@pytest.mark.asyncio
async def test_text_path_publishes_exact_device_and_fact() -> None:
    extraction, section, document, ir = _fixture()
    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_LLM(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert repository.finalized is not None
    status, devices, issues = repository.finalized
    assert status is BidDeviceLibraryStatus.COMPLETED
    assert issues == ()
    assert devices[0].device.name == "监护仪"
    assert devices[0].facts[0].fact_text == "用途：临床监护"


@pytest.mark.asyncio
async def test_pdf_path_never_loads_source_for_bold_detection() -> None:
    extraction, section, document, ir = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    repository = _LibraryRepository(extraction)
    artifacts = _ArtifactReader(ir)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=artifacts,
        typography_extractor=_Typography(),
        llm=_LLM(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert artifacts.source_opened is False


@pytest.mark.asyncio
async def test_all_unknown_candidates_use_confirmed_multi_device_table() -> None:
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    table_ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block(
                        "table",
                        DocumentBlockType.TABLE,
                        "字段 | 参数\n设备名称：监护仪 | 采样率：1000Hz",
                    ),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _TableLLM(_LLM):
        def __init__(self) -> None:
            self.cross_reference_cell_ids: tuple[str, ...] = ()

        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(line_id=line.line_id, device_names=())
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

        async def detect_cross_reference(self, cells):
            self.cross_reference_cell_ids = tuple(cell.cell_id for cell in cells)
            return TableCrossReferenceOutput(
                verdict=CrossReferenceVerdict.NO_REFERENCE
            )

        async def identify_table_device_name_cells(self, cells):
            assert tuple(cell.text for cell in cells) == ("设备名称：监护仪",)
            return TableDeviceCellIdentificationOutput(
                cells=(
                    TableDeviceCellResult(
                        cell_id="table:r1c0",
                        device_names=("监护仪",),
                    ),
                )
            )

        async def identify_table_device_names(self, grid):
            raise AssertionError("设备名识别阶段不得再发送整表")

        async def extract_table_facts(self, device_name, grid):
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text="采样率",
                        value_text="1000Hz",
                        source_ids=("table:r1c1",),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    llm = _TableLLM()
    vision = _Vision()
    artifacts = _ArtifactReader(table_ir)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=artifacts,
        typography_extractor=_Typography(),
        llm=llm,
        vision=vision,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert artifacts.source_opened is False
    assert vision.called is False
    assert llm.cross_reference_cell_ids == ("table:r1c0", "table:r1c1")
    assert repository.finalized is not None
    assert repository.finalized[1][0].facts[0].fact_text == "采样率：1000Hz"


@pytest.mark.asyncio
async def test_pdf_table_without_keyword_opens_source_only_for_visual_fallback() -> None:
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block(
                        "table",
                        DocumentBlockType.TABLE,
                        "设备 | 参数\nOCR无法回匹配 | 采样率：1000Hz",
                    ),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _VisualFallbackLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(line_id=line.line_id, device_names=())
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

        async def identify_table_device_name_cells(self, cells):
            raise AssertionError("没有关键词格时不得调用文本设备名识别")

        async def identify_table_device_names(self, grid):
            raise AssertionError("不得回退为整表文本设备名识别")

        async def extract_table_facts(self, device_name, grid):
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text="采样率",
                        value_text="1000Hz",
                        source_ids=("table:r1c1",),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    artifacts = _ArtifactReader(ir)
    vision = _Vision(
        VisionTableDeviceNameOutput(
            devices=(
                VisionTableDeviceName(
                    device_name="监护仪",
                    source_block_id="table",
                    source_row_index=1,
                ),
            )
        )
    )
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=artifacts,
        typography_extractor=_Typography(),
        llm=_VisualFallbackLLM(),
        vision=vision,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert artifacts.source_opened is True
    assert vision.called is True
    assert repository.finalized is not None
    assert repository.vision_model_name == "vision-model"
    device = repository.finalized[1][0].device
    assert device.name == "监护仪"
    assert device.source_refs[0].block_id == "table"
    assert device.source_refs[0].table_row == 1
    assert device.source_refs[0].table_column is None


@pytest.mark.asyncio
async def test_label_only_keyword_uses_visual_and_empty_result_is_business_review() -> None:
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block(
                        "table",
                        DocumentBlockType.TABLE,
                        "字段 | 参数\n设备名称 | 采样率：1000Hz",
                    ),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _LabelOnlyLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(line_id=line.line_id, device_names=())
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

        async def identify_table_device_name_cells(self, cells):
            assert tuple(cell.text for cell in cells) == ("设备名称",)
            return TableDeviceCellIdentificationOutput(
                cells=(
                    TableDeviceCellResult(
                        cell_id="table:r1c0",
                        device_names=(),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    vision = _Vision()
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_LabelOnlyLLM(),
        vision=vision,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
    assert "TABLE_VISION_DEVICE_UNKNOWN" in result.review_issues
    assert vision.called is True
    assert repository.vision_model_name == "vision-model"


@pytest.mark.asyncio
async def test_docx_table_without_keyword_is_reviewed_without_visual_or_whole_table_llm() -> None:
    extraction, section, document, _ = _fixture()
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block(
                        "table",
                        DocumentBlockType.TABLE,
                        "设备 | 参数\n监护仪 | 采样率：1000Hz",
                    ),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _DocxFallbackLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(line_id=line.line_id, device_names=())
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

        async def identify_table_device_name_cells(self, cells):
            raise AssertionError("没有关键词格时不得调用文本设备名识别")

        async def identify_table_device_names(self, grid):
            raise AssertionError("DOCX 不得发送整表查找设备名")

    repository = _LibraryRepository(extraction)
    vision = _Vision()
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_DocxFallbackLLM(),
        vision=vision,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
    assert "DOCX_TABLE_VISION_UNAVAILABLE" in result.review_issues
    assert vision.called is False


@pytest.mark.asyncio
async def test_pdf_visual_technical_error_is_classified_as_failed_vision_stage() -> None:
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block(
                        "table",
                        DocumentBlockType.TABLE,
                        "设备 | 参数\n监护仪 | 采样率：1000Hz",
                    ),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _VisualTechnicalFailureLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(line_id=line.line_id, device_names=())
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

    class _FailingVision:
        model_name = "vision-model"

        async def identify_device_names(self, pdf_stream, table_group):
            raise TimeoutError("remote timeout with no response body")

    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=_LibraryRepository(extraction),
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_VisualTechnicalFailureLLM(),
        vision=_FailingVision(),
    )

    with pytest.raises(BidDeviceLibraryExecutionError) as captured:
        await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert captured.value.stage is BidDeviceLibraryFailureStage.VISION
    assert captured.value.error_code == "TABLE_VISION_IDENTIFICATION_FAILED"


@pytest.mark.asyncio
async def test_visual_names_conflicting_on_one_source_row_require_review() -> None:
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block(
                        "table",
                        DocumentBlockType.TABLE,
                        "设备 | 参数\n待识别 | 采样率：1000Hz",
                    ),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _ConflictLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(line_id=line.line_id, device_names=())
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

        async def extract_table_facts(self, device_name, grid):
            raise AssertionError("同一来源行冲突时不得提取事实")

    vision = _Vision(
        VisionTableDeviceNameOutput(
            devices=(
                VisionTableDeviceName(
                    device_name="监护仪",
                    source_block_id="table",
                    source_row_index=1,
                ),
                VisionTableDeviceName(
                    device_name="除颤仪",
                    source_block_id="table",
                    source_row_index=1,
                ),
            )
        )
    )
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=_LibraryRepository(extraction),
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_ConflictLLM(),
        vision=vision,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
    assert "TABLE_DEVICE_ROW_CONFLICT" in result.review_issues


@pytest.mark.asyncio
async def test_multiple_table_groups_publish_complete_device_when_visual_group_is_unknown() -> None:
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block(
                        "complete-table",
                        DocumentBlockType.TABLE,
                        "字段 | 参数\n设备名称：监护仪 | 采样率：1000Hz",
                    ),
                    _block(
                        "unknown-table",
                        DocumentBlockType.TABLE,
                        "设备 | 参数\n待识别 | 波形模式",
                    ),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _PartialLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(line_id=line.line_id, device_names=())
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

        async def identify_table_device_name_cells(self, cells):
            return TableDeviceCellIdentificationOutput(
                cells=(
                    TableDeviceCellResult(
                        cell_id="complete-table:r1c0",
                        device_names=("监护仪",),
                    ),
                )
            )

        async def extract_table_facts(self, device_name, grid):
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text="采样率",
                        value_text="1000Hz",
                        source_ids=("complete-table:r1c1",),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_PartialLLM(),
        vision=_Vision(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
    assert "TABLE_VISION_DEVICE_UNKNOWN" in result.review_issues
    assert repository.finalized is not None
    assert tuple(bundle.device.name for bundle in repository.finalized[1]) == ("监护仪",)
    assert repository.finalized[1][0].facts[0].fact_text == "采样率：1000Hz"


@pytest.mark.asyncio
async def test_cross_page_single_row_fragments_are_validated_after_grouping() -> None:
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block(
                        "table-header",
                        DocumentBlockType.TABLE,
                        "字段 | 参数",
                    ),
                ),
            ),
            DocumentPage(
                document_order=2,
                physical_page_number=2,
                blocks=(
                    _block(
                        "table-data",
                        DocumentBlockType.TABLE,
                        "设备名称：监护仪 | 采样率：1000Hz",
                    ),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _CrossPageLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(line_id=line.line_id, device_names=())
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            assert len(grid.rows) == 2
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

        async def identify_table_device_name_cells(self, cells):
            return TableDeviceCellIdentificationOutput(
                cells=(
                    TableDeviceCellResult(
                        cell_id="table-data:r0c0",
                        device_names=("监护仪",),
                    ),
                )
            )

        async def extract_table_facts(self, device_name, grid):
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text="采样率",
                        value_text="1000Hz",
                        source_ids=("table-data:r0c1",),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    artifacts = _ArtifactReader(ir)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=artifacts,
        typography_extractor=_Typography(),
        llm=_CrossPageLLM(),
        vision=_Vision(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert artifacts.source_opened is False
    assert repository.finalized is not None
    assert repository.finalized[1][0].device.name == "监护仪"


@pytest.mark.asyncio
async def test_pdf_caption_boundaries_emit_zero_candidate_stages_and_use_only_inner_table() -> None:
    """caption 章节定位成功后应显式记录两个零候选阶段，再只处理第四章内表格。"""
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    section = section.model_copy(
        update={
            "selected_section_identifier": "第四章",
            "candidates": (
                TenderTopLevelSection(
                    identifier="第四章",
                    title="设备及主要参数要求.",
                    source_block_id="toc",
                ),
            ),
        }
    )
    table_ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="MinerU",
        parser_version="official-api-v4",
        parser_backend="pipeline",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=33,
                blocks=(
                    _block("toc", DocumentBlockType.INDEX, "第四章 设备及主要参数要求"),
                    _block(
                        "start-caption",
                        DocumentBlockType.TEXT,
                        "第四章 设备及主要参数要求",
                        artifact="content_list.json",
                        source_pointer="/476/table_caption/0",
                    ),
                    _block(
                        "inside-table",
                        DocumentBlockType.TABLE,
                        "字段 | 参数\n设备名称：64排CT | 机架孔径：≥70cm",
                        artifact="content_list.json",
                        source_pointer="/476",
                    ),
                    _block(
                        "end-caption",
                        DocumentBlockType.TEXT,
                        "第五章 合同格式及合同条款",
                        artifact="content_list.json",
                        source_pointer="/477/table_caption/0",
                    ),
                    _block(
                        "outside-table",
                        DocumentBlockType.TABLE,
                        "合同 | 内容\n编号 | 1",
                    ),
                ),
            ),
        ),
    )

    class _CaptionTableLLM(_LLM):
        def __init__(self) -> None:
            self.header_block_ids: list[str] = []

        async def classify_table_header(self, grid):
            self.header_block_ids.append(grid.block_id)
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

        async def identify_table_device_name_cells(self, cells):
            return TableDeviceCellIdentificationOutput(
                cells=(
                    TableDeviceCellResult(
                        cell_id="inside-table:r1c0",
                        device_names=("64排CT",),
                    ),
                )
            )

        async def extract_table_facts(self, device_name, grid):
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text="机架孔径",
                        value_text="≥70cm",
                        source_ids=("inside-table:r1c1",),
                    ),
                )
            )

    observer = _StageObserver()
    llm = _CaptionTableLLM()
    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(table_ir),
        typography_extractor=_Typography(),
        llm=llm,
        stage_observer=observer,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert llm.header_block_ids == ["table-group:inside-table"]
    assert [event.stage for event in observer.events] == [
        BidDeviceExtractionStage.SECTION_BODY_LOCATED,
        BidDeviceExtractionStage.ANNEX_CANDIDATES_EXTRACTED,
        BidDeviceExtractionStage.HEADING_CANDIDATES_EXTRACTED,
        BidDeviceExtractionStage.PATH_SELECTED,
    ]
    body_event, annex_event, heading_event, path_event = observer.events
    assert body_event.start_page_number == 33
    assert body_event.end_page_number == 33
    assert body_event.start_source_kind == "TABLE_CAPTION"
    assert body_event.end_source_kind == "TABLE_CAPTION"
    assert annex_event.candidate_count == 0
    assert heading_event.candidate_count == 0
    assert path_event.branch is BidDeviceExtractionBranch.TABLE_FALLBACK
    assert path_event.table_count == 1


@pytest.mark.asyncio
async def test_ambiguous_pdf_caption_boundary_emits_review_without_llm_calls() -> None:
    """边界歧义必须先发出受限阶段事件，再以人工复核终止且不触发设备 LLM。"""
    extraction, section, document, _ = _fixture()
    document = replace(document, file_format=DocumentFormat.PDF)
    section = section.model_copy(
        update={
            "selected_section_identifier": "第四章",
            "candidates": (
                TenderTopLevelSection(
                    identifier="第四章",
                    title="设备及主要参数要求",
                    source_block_id="toc",
                ),
            ),
        }
    )
    ambiguous_ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="MinerU",
        parser_version="official-api-v4",
        parser_backend="pipeline",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=33,
                blocks=(
                    _block("toc", DocumentBlockType.INDEX, "第四章 设备及主要参数要求"),
                    _block(
                        "start-1",
                        DocumentBlockType.TEXT,
                        "第四章 设备及主要参数要求",
                        artifact="content_list.json",
                        source_pointer="/1/table_caption/0",
                    ),
                    _block(
                        "start-2",
                        DocumentBlockType.TEXT,
                        "第四章 设备及主要参数要求",
                        artifact="content_list.json",
                        source_pointer="/2/table_caption/0",
                    ),
                ),
            ),
        ),
    )

    class _NoCallLLM(_LLM):
        async def identify_device_lines(self, lines):
            raise AssertionError("ambiguous boundary must stop before device LLM")

    observer = _StageObserver()
    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ambiguous_ir),
        typography_extractor=_Typography(),
        llm=_NoCallLLM(),
        stage_observer=observer,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
    assert result.review_issues == ("SECTION_BOUNDARY_UNRESOLVED",)
    assert [event.stage for event in observer.events] == [
        BidDeviceExtractionStage.SECTION_BOUNDARY_UNRESOLVED
    ]


@pytest.mark.asyncio
async def test_annex_device_uses_first_following_markdown_table_and_blocks_other_paths() -> None:
    extraction, section, document, _ = _fixture()
    annex_ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("annex", DocumentBlockType.TEXT, "附表1：监护仪"),
                    _block(
                        "table",
                        DocumentBlockType.TABLE,
                        "参数 | 要求\n采样率 | 1000Hz",
                    ),
                    _block("title-device", DocumentBlockType.TITLE, "除颤仪"),
                    _block("fact", DocumentBlockType.TEXT, "用途：除颤"),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _AnnexLLM(_LLM):
        table_fact_calls = 0

        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(
                        line_id=line.line_id,
                        device_names=(
                            ("监护仪",) if line.line_id == "annex:0" else ("除颤仪",)
                        ),
                    )
                    for line in lines
                )
            )

        async def extract_table_facts(self, device_name, grid):
            self.table_fact_calls += 1
            assert device_name == "监护仪"
            assert grid.block_id == "table"
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text="采样率",
                        value_text="1000Hz",
                        source_ids=("table:r1c0", "table:r1c1"),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    llm = _AnnexLLM()
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(annex_ir),
        typography_extractor=_Typography(),
        llm=llm,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert llm.table_fact_calls == 1
    assert repository.finalized is not None
    assert [bundle.device.name for bundle in repository.finalized[1]] == ["监护仪"]


@pytest.mark.asyncio
async def test_pdf_embedded_annex_row_uses_the_complete_annex_path() -> None:
    """PDF 仅跳过粗体，表内附表仍必须绑定后续参数子表并禁止进入兜底。"""
    extraction, section, document, _ = _fixture()
    document = replace(
        document,
        file_name="tender.pdf",
        file_format=DocumentFormat.PDF,
        object_key="source.pdf",
    )
    pdf_ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="MinerU",
        parser_version="official-api-v4",
        parser_backend="pipeline",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=23,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block(
                        "table",
                        DocumentBlockType.TABLE,
                        "<table>"
                        "<tr><td>附表七：自动</td><td>粪便</td>"
                        "<td>处理分析系统 是否允许进口：否</td></tr>"
                        "<tr><th>参数性质</th><th>序号</th><th>具体技术参数</th></tr>"
                        "<tr><td></td><td>1</td>"
                        "<td>设备用途：用于粪便样本全自动检测</td></tr>"
                        "</table>",
                    ),
                ),
            ),
        ),
    )

    class _PdfAnnexLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(
                        line_id=line.line_id,
                        device_names=("自动粪便处理分析系统",),
                    )
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            raise AssertionError("PDF annex hit must not enter table fallback")

        async def extract_table_facts(self, device_name, grid):
            assert device_name == "自动粪便处理分析系统"
            assert [[cell.text for cell in row] for row in grid.rows] == [
                ["参数性质", "序号", "具体技术参数"],
                ["", "1", "设备用途：用于粪便样本全自动检测"],
            ]
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text="设备用途",
                        value_text="用于粪便样本全自动检测",
                        source_ids=("table:r2c2",),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    artifacts = _ArtifactReader(pdf_ir)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=artifacts,
        typography_extractor=_Typography(),
        llm=_PdfAnnexLLM(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert artifacts.source_opened is False
    assert repository.finalized is not None
    assert repository.finalized[1][0].device.name == "自动粪便处理分析系统"


@pytest.mark.asyncio
async def test_annex_fact_contract_rejection_reviews_one_device_and_publishes_others() -> None:
    """单个设备的 LLM 原文契约错误不得抹掉此前已完成的其他附表设备。"""
    extraction, section, document, _ = _fixture()
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("annex-1", DocumentBlockType.TEXT, "附表一：监护仪"),
                    _block("table-1", DocumentBlockType.TABLE, "参数 | 要求\n用途 | 临床监护"),
                    _block("annex-2", DocumentBlockType.TEXT, "附表二：麻醉机"),
                    _block("table-2", DocumentBlockType.TABLE, "参数 | 要求\n用途 | 手术麻醉"),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _PartiallyInvalidAnnexLLM(_LLM):
        async def identify_device_lines(self, lines):
            names = {"annex-1:0": "监护仪", "annex-2:0": "麻醉机"}
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(
                        line_id=line.line_id,
                        device_names=((names[line.line_id],) if line.line_id in names else ()),
                    )
                    for line in lines
                )
            )

        async def extract_table_facts(self, device_name, grid):
            if device_name == "麻醉机":
                raise ValueError("fact statement must occur in cited source text")
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text="用途",
                        value_text="临床监护",
                        source_ids=("table-1:r1c0", "table-1:r1c1"),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_PartiallyInvalidAnnexLLM(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
    assert result.partial is True
    assert "FACT_SOURCE_CONTRACT_REJECTED" in result.review_issues
    assert repository.finalized is not None
    assert [bundle.device.name for bundle in repository.finalized[1]] == ["监护仪"]


@pytest.mark.asyncio
async def test_annex_table_fact_truncation_rebatches_complete_logical_rows() -> None:
    """输出超限只缩小事实批次，所有逻辑行最终仍应各提取一次。"""
    extraction, section, document, _ = _fixture()
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("annex", DocumentBlockType.TEXT, "附表：监护仪"),
                    _block(
                        "table",
                        DocumentBlockType.TABLE,
                        "参数 | 要求\n"
                        "用途 | 临床监护\n"
                        "采样率 | 1000Hz\n"
                        "通道数 | 12\n"
                        "续航 | 8小时",
                    ),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )
    requested_row_counts: list[int] = []

    class _TruncatedThenCompleteLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(
                        line_id=line.line_id,
                        device_names=(("监护仪",) if line.line_id == "annex:0" else ()),
                    )
                    for line in lines
                )
            )

        async def extract_table_facts(self, device_name, grid):
            requested_row_counts.append(len(grid.rows))
            if len(grid.rows) > 3:
                raise BidDeviceLLMOutputTruncatedError(
                    "LLM JSON output was truncated"
                )
            return SegmentFactExtractionOutput(
                facts=tuple(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text=row[0].text,
                        value_text=row[1].text,
                        source_ids=(row[0].cell_id, row[1].cell_id),
                    )
                    for row in grid.rows[1:]
                )
            )

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_TruncatedThenCompleteLLM(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert requested_row_counts == [5, 3, 3]
    assert repository.finalized is not None
    bundle = repository.finalized[1][0]
    assert bundle.device.name == "监护仪"
    assert bundle.device.fact_count == 4
    assert [fact.key_text for fact in bundle.facts] == [
        "用途",
        "采样率",
        "通道数",
        "续航",
    ]


@pytest.mark.asyncio
async def test_irreducible_table_fact_truncation_requires_review_without_looping() -> None:
    """单个逻辑数据行仍超限时不得拆格、无限重试或发布残缺设备。"""
    extraction, section, document, _ = _fixture()
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("annex", DocumentBlockType.TEXT, "附表：监护仪"),
                    _block("table", DocumentBlockType.TABLE, "参数 | 要求\n用途 | 临床监护"),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )
    request_count = 0

    class _AlwaysTruncatedLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(
                        line_id=line.line_id,
                        device_names=(("监护仪",) if line.line_id == "annex:0" else ()),
                    )
                    for line in lines
                )
            )

        async def extract_table_facts(self, device_name, grid):
            nonlocal request_count
            request_count += 1
            raise BidDeviceLLMOutputTruncatedError(
                "LLM JSON output was truncated"
            )

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_AlwaysTruncatedLLM(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert request_count == 1
    assert result.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
    assert "FACT_OUTPUT_TRUNCATED" in result.review_issues
    assert repository.finalized is not None
    assert repository.finalized[1] == ()


@pytest.mark.asyncio
async def test_heading_fact_truncation_rebatches_complete_source_lines() -> None:
    """标题区间事实响应超限后按完整来源行二分，并保持所有事实顺序。"""
    extraction, section, document, _ = _fixture()
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("device", DocumentBlockType.TITLE, "监护仪"),
                    _block("fact-1", DocumentBlockType.TEXT, "用途：临床监护"),
                    _block("fact-2", DocumentBlockType.TEXT, "采样率：1000Hz"),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )
    requested_source_counts: list[int] = []

    class _TruncatedHeadingLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(
                        line_id=line.line_id,
                        device_names=(("监护仪",) if line.text == "监护仪" else ()),
                    )
                    for line in lines
                )
            )

        async def extract_segment_facts(self, device_name, items):
            requested_source_counts.append(len(items))
            if len(items) > 2:
                raise BidDeviceLLMOutputTruncatedError(
                    "LLM JSON output was truncated"
                )
            facts = []
            for item in items:
                if "：" not in item.text:
                    continue
                key, value = item.text.split("：", maxsplit=1)
                facts.append(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text=key,
                        value_text=value,
                        source_ids=(item.source_id,),
                    )
                )
            return SegmentFactExtractionOutput(facts=tuple(facts))

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_TruncatedHeadingLLM(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert requested_source_counts == [3, 1, 2]
    assert repository.finalized is not None
    bundle = repository.finalized[1][0]
    assert [fact.key_text for fact in bundle.facts] == ["用途", "采样率"]


@pytest.mark.asyncio
async def test_annex_lines_sharing_one_table_are_reviewed_as_a_group() -> None:
    extraction, section, document, _ = _fixture()
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("annex-1", DocumentBlockType.TEXT, "附表1：监护仪"),
                    _block("annex-2", DocumentBlockType.TEXT, "附表2：除颤仪"),
                    _block("table", DocumentBlockType.TABLE, "参数 | 要求\n用途 | 临床"),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _SharedTableLLM(_LLM):
        async def identify_device_lines(self, lines):
            names = {"annex-1:0": "监护仪", "annex-2:0": "除颤仪"}
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(
                        line_id=line.line_id,
                        device_names=((names[line.line_id],) if line.line_id in names else ()),
                    )
                    for line in lines
                )
            )

        async def extract_table_facts(self, device_name, grid):
            raise AssertionError("共享表整组不得进入事实提取")

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_SharedTableLLM(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
    assert "ANNEX_TABLE_SHARED" in result.review_issues
    assert repository.finalized is not None
    assert repository.finalized[1] == ()


@pytest.mark.asyncio
async def test_contiguous_table_device_rows_keep_only_the_last_row() -> None:
    extraction, section, document, _ = _fixture()
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block(
                        "table",
                        DocumentBlockType.TABLE,
                        "字段 | 参数\n设备名称：监护仪 | 采样率\n设备名称：除颤仪 | 双相波\n设备名称：呼吸机 | 潮气量",
                    ),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _SpacingLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(line_id=line.line_id, device_names=())
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

        async def identify_table_device_name_cells(self, cells):
            return TableDeviceCellIdentificationOutput(
                cells=tuple(
                    TableDeviceCellResult(
                        cell_id=cell.cell_id,
                        device_names=(cell.text.split("：", maxsplit=1)[1],),
                    )
                    for cell in cells
                )
            )

        async def extract_table_facts(self, device_name, grid):
            assert device_name == "呼吸机"
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text="参数",
                        value_text="潮气量",
                        source_ids=("table:r3c1",),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_SpacingLLM(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert repository.finalized is not None
    assert tuple(bundle.device.name for bundle in repository.finalized[1]) == ("呼吸机",)


@pytest.mark.asyncio
async def test_multi_device_line_is_reviewed_while_complete_device_is_published() -> None:
    extraction, section, document, _ = _fixture()
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("many", DocumentBlockType.TITLE, "监护仪、除颤仪"),
                    _block("orphan", DocumentBlockType.TEXT, "参数：不得自动归属"),
                    _block("device", DocumentBlockType.TITLE, "呼吸机"),
                    _block("fact", DocumentBlockType.TEXT, "用途：呼吸支持"),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )

    class _MultiLLM(_LLM):
        async def identify_device_lines(self, lines):
            names = {
                "监护仪、除颤仪": ("监护仪", "除颤仪"),
                "呼吸机": ("呼吸机",),
            }
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(
                        line_id=line.line_id,
                        device_names=names.get(line.text, ()),
                    )
                    for line in lines
                )
            )

        async def extract_segment_facts(self, device_name, items):
            source = next(item for item in items if "呼吸支持" in item.text)
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text="用途",
                        value_text="呼吸支持",
                        source_ids=(source.source_id,),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_MultiLLM(),
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
    assert result.partial is True
    assert repository.finalized is not None
    _, devices, issues = repository.finalized
    assert [bundle.device.name for bundle in devices] == ["呼吸机"]
    assert issues == ("MULTIPLE_DEVICES_IN_LINE",)


@pytest.mark.asyncio
async def test_heading_text_facts_split_at_thirty_candidate_lines() -> None:
    """标题路径按非空来源行计数，31 个候选字段必须拆为 30 + 1。"""
    extraction, section, document, _ = _fixture()
    parameter_lines = tuple(f"参数{i}：值{i}" for i in range(30))
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("device", DocumentBlockType.TITLE, "监护仪"),
                    _block("facts", DocumentBlockType.TEXT, "\n".join(parameter_lines)),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )
    requested_counts: list[int] = []

    class _BatchingLLM(_LLM):
        async def extract_segment_facts(self, device_name, items):
            requested_counts.append(len(items))
            return SegmentFactExtractionOutput(
                facts=tuple(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text=item.text.split("：", maxsplit=1)[0],
                        value_text=item.text.split("：", maxsplit=1)[1],
                        source_ids=(item.source_id,),
                    )
                    for item in items
                    if "：" in item.text
                )
            )

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_BatchingLLM(),
        fact_batch_max_fields=30,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    # 标题设备行也属于文本证据，因此它与 30 条参数行合计 31 个完整来源单位。
    assert requested_counts == [30, 1]
    assert repository.finalized is not None
    assert repository.finalized[1][0].device.fact_count == 30


@pytest.mark.asyncio
async def test_annex_table_batches_cap_data_rows_and_deduplicate_repeated_header_fact() -> None:
    """附表数据行按 30 + 1 分批；表头不占配额且其完全重复事实只保存一次。"""
    extraction, section, document, _ = _fixture()
    table_rows = ["参数 | 要求", *(f"参数{i} | 值{i}" for i in range(31))]
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("annex", DocumentBlockType.TEXT, "附表：监护仪"),
                    _block("table", DocumentBlockType.TABLE, "\n".join(table_rows)),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )
    requested_data_rows: list[int] = []

    class _BatchingAnnexLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(
                        line_id=line.line_id,
                        device_names=(("监护仪",) if line.line_id == "annex:0" else ()),
                    )
                    for line in lines
                )
            )

        async def extract_table_facts(self, device_name, grid):
            requested_data_rows.append(len(grid.rows) - 1)
            header = grid.rows[0]
            return SegmentFactExtractionOutput(
                facts=(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text=header[0].text,
                        value_text=header[1].text,
                        source_ids=(header[0].cell_id, header[1].cell_id),
                    ),
                )
            )

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_BatchingAnnexLLM(),
        fact_batch_max_fields=30,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert requested_data_rows == [30, 1]
    assert repository.finalized is not None
    bundle = repository.finalized[1][0]
    assert bundle.device.fact_count == 1
    assert [(fact.key_text, fact.value_text) for fact in bundle.facts] == [
        ("参数", "要求")
    ]


def test_tender_handler_rejects_non_positive_fact_batch_limit() -> None:
    extraction, section, document, ir = _fixture()
    with pytest.raises(ValueError, match="fact batch field limit must be positive"):
        RunBidDeviceLibraryExtractionHandler(
            document_repository=_SingleRepository(document),
            section_repository=_SingleRepository(section),
            library_repository=_LibraryRepository(extraction),
            artifact_reader=_ArtifactReader(ir),
            typography_extractor=_Typography(),
            llm=_LLM(),
            fact_batch_max_fields=0,
        )


@pytest.mark.asyncio
async def test_table_fallback_repeats_device_row_without_consuming_field_quota() -> None:
    """兜底切片每批重复表头和设备行，但 31 条可变参数仍应拆为 30 + 1。"""
    extraction, section, document, _ = _fixture()
    table_rows = [
        "字段 | 参数",
        "设备名称：监护仪 | 型号A",
        *(f"参数{i} | 值{i}" for i in range(31)),
    ]
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("table", DocumentBlockType.TABLE, "\n".join(table_rows)),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )
    requested_data_rows: list[int] = []

    class _FallbackBatchingLLM(_LLM):
        async def identify_device_lines(self, lines):
            return DeviceLineIdentificationOutput(
                lines=tuple(
                    DeviceLineResult(line_id=line.line_id, device_names=())
                    for line in lines
                )
            )

        async def classify_table_header(self, grid):
            return TableHeaderAssessmentOutput(
                verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
            )

        async def detect_cross_reference(self, cells):
            return TableCrossReferenceOutput(
                verdict=CrossReferenceVerdict.NO_REFERENCE,
            )

        async def identify_table_device_name_cells(self, cells):
            return TableDeviceCellIdentificationOutput(
                cells=tuple(
                    TableDeviceCellResult(
                        cell_id=cell.cell_id,
                        device_names=(("监护仪",) if "设备名称" in cell.text else ()),
                    )
                    for cell in cells
                )
            )

        async def extract_table_facts(self, device_name, grid):
            assert grid.rows[1][0].text == "设备名称：监护仪"
            requested_data_rows.append(len(grid.rows) - 2)
            return SegmentFactExtractionOutput(
                facts=tuple(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text=row[0].text,
                        value_text=row[1].text,
                        source_ids=(row[0].cell_id, row[1].cell_id),
                    )
                    for row in grid.rows[2:]
                )
            )

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_FallbackBatchingLLM(),
        fact_batch_max_fields=30,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert requested_data_rows == [30, 1]
    assert repository.finalized is not None
    assert repository.finalized[1][0].device.fact_count == 31


@pytest.mark.asyncio
async def test_heading_embedded_table_counts_each_logical_data_row() -> None:
    """标题区间内的表格不能折叠成一个文本字段，必须按逻辑数据行 30 + 1 分批。"""
    extraction, section, document, _ = _fixture()
    table_rows = ["参数 | 要求", *(f"参数{i} | 值{i}" for i in range(31))]
    ir = DocumentIR(
        schema_version="2.0",
        document_id=str(document.id),
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=15,
                blocks=(
                    _block("start", DocumentBlockType.TITLE, "第三章 技术要求"),
                    _block("device", DocumentBlockType.TITLE, "监护仪"),
                    _block("table", DocumentBlockType.TABLE, "\n".join(table_rows)),
                    _block("end", DocumentBlockType.TITLE, "第四章 合同"),
                ),
            ),
        ),
    )
    requested_data_rows: list[int] = []

    class _HeadingTableLLM(_LLM):
        async def extract_segment_facts(self, device_name, items):
            # 起始设备标题仍作为文本证据发送，但不能被伪造成参数事实。
            assert [item.text for item in items] == ["监护仪"]
            return SegmentFactExtractionOutput()

        async def extract_table_facts(self, device_name, grid):
            requested_data_rows.append(len(grid.rows) - 1)
            return SegmentFactExtractionOutput(
                facts=tuple(
                    AtomicFactOutput(
                        kind=BidDeviceFactKind.KEY_VALUE,
                        key_text=row[0].text,
                        value_text=row[1].text,
                        source_ids=(row[0].cell_id, row[1].cell_id),
                    )
                    for row in grid.rows[1:]
                )
            )

    repository = _LibraryRepository(extraction)
    handler = RunBidDeviceLibraryExtractionHandler(
        document_repository=_SingleRepository(document),
        section_repository=_SingleRepository(section),
        library_repository=repository,
        artifact_reader=_ArtifactReader(ir),
        typography_extractor=_Typography(),
        llm=_HeadingTableLLM(),
        fact_batch_max_fields=30,
    )

    result = await handler.execute(extraction.id, worker_id="worker", generation=1)

    assert result.status is BidDeviceLibraryStatus.COMPLETED
    assert requested_data_rows == [30, 1]
    assert repository.finalized is not None
    bundle = repository.finalized[1][0]
    assert bundle.device.fact_count == 31
    assert all(
        ref.physical_page_number == 15
        for fact in bundle.facts
        for ref in fact.source_refs
    )
