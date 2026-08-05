from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from app.agents.product_scope_output_schemas import (
    CandidateSelectionOutput,
    EvidenceCandidate,
    ProductExtractionOutput,
    SelectedEvidenceCandidate,
)
from app.application.classify_product_document_scope import (
    RunProductScopeAnalysisHandler,
    StartProductScopeAnalysisHandler,
)
from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
    DocumentPaginationKind,
    DocumentSourceLocatorKind,
)
from app.domain.ori_document import DocumentFormat, OriDocument
from app.domain.product_document_scope import (
    ProductIdentity,
    ProductScopeAnalysis,
    ProductScopeAnalysisStage,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)


NOW = datetime(2026, 8, 4, 4, 0, tzinfo=UTC)


def _output(
    decision: ProductScopeDecision,
    models: tuple[str, ...] = (),
    evidence: tuple[str, ...] = (),
) -> ProductExtractionOutput:
    return ProductExtractionOutput(
        decision=decision,
        products=[{"model": model} for model in models],
        evidence_block_ids=list(evidence),
        reason="测试输出",
    )


def _document(document_id: UUID | None = None) -> OriDocument:
    return OriDocument(
        id=document_id or uuid4(),
        file_name="ECG产品说明书.pdf",
        file_format=DocumentFormat.PDF,
        file_hash="a" * 64,
        version=1,
        upload_date=NOW,
        page_count=None,
        object_key="ori-documents/aa/source.pdf",
    )


def _ir(
    page_count: int,
    *,
    title_page_numbers: frozenset[int] = frozenset({1, 15}),
) -> DocumentIR:
    pages: list[DocumentPage] = []
    for page_number in range(1, page_count + 1):
        blocks: tuple[DocumentBlock, ...] = ()
        if page_number in title_page_numbers:
            block_id = f"title-{page_number}"
            blocks = (
                DocumentBlock(
                    id=block_id,
                    type=DocumentBlockType.TITLE,
                    text=f"第{page_number}页产品型号",
                    level=1,
                    bbox=None,
                    source=DocumentBlockSource(
                        artifact="content_list.json",
                        source_pointer=f"/{block_id}",
                        mineru_page_idx=page_number - 1,
                    ),
                ),
                DocumentBlock(
                    id=f"body-{page_number}",
                    type=DocumentBlockType.TEXT,
                    text=f"第{page_number}页正文",
                    bbox=None,
                    source=DocumentBlockSource(
                        artifact="content_list.json",
                        source_pointer=f"/body-{page_number}",
                        mineru_page_idx=page_number - 1,
                    ),
                ),
            )
        pages.append(
            DocumentPage(
                physical_page_number=page_number,
                printed_page_label=str(page_number),
                blocks=blocks,
            )
        )
    return DocumentIR(
        schema_version="1.0",
        document_id="doc",
        parser_name="MinerU",
        parser_version="3.4.4",
        parser_backend="pipeline",
        pages=tuple(pages),
    )


class FakeDocumentRepository:
    def __init__(self, document: OriDocument) -> None:
        self.document = document
        self.updated_page_count: int | None = None

    async def get_by_id(self, document_id: UUID) -> OriDocument | None:
        return self.document if self.document.id == document_id else None

    async def update_page_count(
        self,
        document_id: UUID,
        page_count: int | None,
    ) -> None:
        assert document_id == self.document.id
        self.updated_page_count = page_count


class FakeAnalysisRepository:
    def __init__(self, document_id: UUID) -> None:
        self.analysis = ProductScopeAnalysis(
            id=uuid4(),
            document_id=document_id,
            status=ProductScopeAnalysisStatus.QUEUED,
            version=1,
            created_at=NOW,
            updated_at=NOW,
        )
        self.steps: list[
            tuple[ProductScopeAnalysisStage, list[str], ProductExtractionOutput]
        ] = []
        self.status_history: list[ProductScopeAnalysisStatus] = []

    def _replace(self, **updates: object) -> ProductScopeAnalysis:
        self.analysis = self.analysis.model_copy(
            update={
                **updates,
                "version": self.analysis.version + 1,
                "updated_at": NOW,
            }
        )
        return self.analysis

    async def create_or_get(self, document_id: UUID) -> ProductScopeAnalysis:
        assert document_id == self.analysis.document_id
        return self.analysis

    async def get_by_id(self, analysis_id: UUID) -> ProductScopeAnalysis | None:
        return self.analysis if analysis_id == self.analysis.id else None

    async def set_status(
        self, analysis_id: UUID, status: ProductScopeAnalysisStatus
    ) -> ProductScopeAnalysis:
        assert analysis_id == self.analysis.id
        self.status_history.append(status)
        return self._replace(status=status)

    async def save_parse_artifacts(
        self, analysis_id: UUID, artifacts: ParsedDocumentArtifacts
    ) -> ProductScopeAnalysis:
        return self._replace(
            page_count=artifacts.document_ir.page_count,
            middle_json_object_key=artifacts.middle_json_object_key,
            content_list_object_key=artifacts.content_list_object_key,
            document_ir_object_key=artifacts.document_ir_object_key,
        )

    async def record_step(
        self,
        analysis_id: UUID,
        stage: ProductScopeAnalysisStage,
        candidate_block_ids: list[str],
        output: ProductExtractionOutput,
    ) -> None:
        self.steps.append((stage, candidate_block_ids, output))

    async def complete(
        self,
        analysis_id: UUID,
        stage: ProductScopeAnalysisStage,
        output: ProductExtractionOutput,
    ) -> ProductScopeAnalysis:
        products = tuple(
            ProductIdentity(name=product.name, model=product.model)
            for product in output.products
        )
        return self._replace(
            status=ProductScopeAnalysisStatus.COMPLETED,
            machine_decision=output.decision,
            final_decision=output.decision,
            products=products,
            source_stage=stage,
        )

    async def require_human_review(self, analysis_id: UUID) -> ProductScopeAnalysis:
        return self._replace(
            status=ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW,
            machine_decision=ProductScopeDecision.UNKNOWN,
            final_decision=ProductScopeDecision.UNKNOWN,
        )


class FakeParser:
    def __init__(self, document_ir: DocumentIR) -> None:
        self.document_ir = document_ir
        self.calls = 0

    async def parse(self, document: OriDocument) -> ParsedDocumentArtifacts:
        self.calls += 1
        return ParsedDocumentArtifacts(
            document_ir=self.document_ir,
            middle_json_object_key="analyses/middle.json",
            content_list_object_key="analyses/content_list.json",
            document_ir_object_key="analyses/document_ir.json",
        )


class FakeAnalyzer:
    def __init__(
        self,
        *,
        title_output: ProductExtractionOutput,
        select: callable,
        extraction_by_heading: dict[str, ProductExtractionOutput] | None = None,
    ) -> None:
        self.title_output = title_output
        self.select = select
        self.extraction_by_heading = extraction_by_heading or {}
        self.selection_calls: list[list[EvidenceCandidate]] = []
        self.extraction_calls: list[tuple[str, str, tuple[str, ...]]] = []

    async def judge_document_title(self, document_title: str) -> ProductExtractionOutput:
        assert document_title == "ECG产品说明书"
        return self.title_output

    async def select_evidence_candidates(
        self, candidates: list[EvidenceCandidate]
    ) -> CandidateSelectionOutput:
        self.selection_calls.append(candidates)
        return self.select(candidates)

    async def extract_product_identities(
        self,
        *,
        heading: str,
        content: str,
        block_ids: tuple[str, ...],
    ) -> ProductExtractionOutput:
        self.extraction_calls.append((heading, content, block_ids))
        return self.extraction_by_heading[heading]


def _none_selected(candidates: list[EvidenceCandidate]) -> CandidateSelectionOutput:
    return CandidateSelectionOutput(selected=[], reason="没有可用候选")


@pytest.mark.asyncio
async def test_start_is_idempotent_for_uploaded_document() -> None:
    document = _document()
    document_repository = FakeDocumentRepository(document)
    analysis_repository = FakeAnalysisRepository(document.id)
    handler = StartProductScopeAnalysisHandler(
        document_repository, analysis_repository
    )

    first = await handler.execute(document.id)
    second = await handler.execute(document.id)

    assert second.id == first.id
    assert second.status is ProductScopeAnalysisStatus.QUEUED


@pytest.mark.asyncio
async def test_title_conclusion_completes_without_mineru() -> None:
    document = _document()
    document_repository = FakeDocumentRepository(document)
    analysis_repository = FakeAnalysisRepository(document.id)
    parser = FakeParser(_ir(20))
    analyzer = FakeAnalyzer(
        title_output=_output(
            ProductScopeDecision.SINGLE,
            ("ECG-1000",),
            ("document-title",),
        ),
        select=_none_selected,
    )
    handler = RunProductScopeAnalysisHandler(
        document_repository, analysis_repository, parser, analyzer
    )

    result = await handler.execute(analysis_repository.analysis.id)

    assert result.status is ProductScopeAnalysisStatus.COMPLETED
    assert result.source_stage is ProductScopeAnalysisStage.DOCUMENT_TITLE
    assert [product.model for product in result.products] == ["ECG-1000"]
    assert parser.calls == 0


@pytest.mark.asyncio
async def test_first_ten_page_title_can_complete_after_title_is_unknown() -> None:
    document = _document()
    document_repository = FakeDocumentRepository(document)
    analysis_repository = FakeAnalysisRepository(document.id)
    parser = FakeParser(_ir(20))

    def select_first(candidates: list[EvidenceCandidate]) -> CandidateSelectionOutput:
        candidate = candidates[0]
        return CandidateSelectionOutput(
            selected=[
                SelectedEvidenceCandidate(
                    block_id=candidate.block_id,
                    block_type=candidate.block_type,
                )
            ],
            reason="产品型号标题",
        )

    analyzer = FakeAnalyzer(
        title_output=_output(ProductScopeDecision.UNKNOWN),
        select=select_first,
        extraction_by_heading={
            "第1页产品型号": _output(
                ProductScopeDecision.MULTIPLE,
                ("ECG-A", "ECG-B"),
                ("title-1", "body-1"),
            )
        },
    )
    handler = RunProductScopeAnalysisHandler(
        document_repository, analysis_repository, parser, analyzer
    )

    result = await handler.execute(analysis_repository.analysis.id)

    assert result.status is ProductScopeAnalysisStatus.COMPLETED
    assert result.source_stage is ProductScopeAnalysisStage.FIRST_10_PAGES
    assert document_repository.updated_page_count == 20
    assert len(analyzer.selection_calls) == 1


@pytest.mark.asyncio
async def test_priority_candidates_stop_after_first_concrete_product() -> None:
    document = _document()
    document_repository = FakeDocumentRepository(document)
    analysis_repository = FakeAnalysisRepository(document.id)
    parser = FakeParser(
        _ir(20, title_page_numbers=frozenset({1, 2, 3, 15}))
    )

    def select_by_priority(
        candidates: list[EvidenceCandidate],
    ) -> CandidateSelectionOutput:
        assert [candidate.block_id for candidate in candidates] == [
            "title-1",
            "title-2",
            "title-3",
        ]
        return CandidateSelectionOutput(
            selected=[
                SelectedEvidenceCandidate(
                    block_id="title-2",
                    block_type=DocumentBlockType.TITLE,
                ),
                SelectedEvidenceCandidate(
                    block_id="title-1",
                    block_type=DocumentBlockType.TITLE,
                ),
                SelectedEvidenceCandidate(
                    block_id="title-3",
                    block_type=DocumentBlockType.TITLE,
                ),
            ],
            reason="按产品型号可能性排序",
        )

    analyzer = FakeAnalyzer(
        title_output=_output(ProductScopeDecision.UNKNOWN),
        select=select_by_priority,
        extraction_by_heading={
            "第2页产品型号": _output(ProductScopeDecision.UNKNOWN),
            "第1页产品型号": _output(
                ProductScopeDecision.SINGLE,
                ("ECG-A",),
                ("title-1", "body-1"),
            ),
            "第3页产品型号": _output(
                ProductScopeDecision.MULTIPLE,
                ("ECG-B", "ECG-C"),
                ("title-3", "body-3"),
            ),
        },
    )
    handler = RunProductScopeAnalysisHandler(
        document_repository, analysis_repository, parser, analyzer
    )

    result = await handler.execute(analysis_repository.analysis.id)

    assert result.status is ProductScopeAnalysisStatus.COMPLETED
    assert result.source_stage is ProductScopeAnalysisStage.FIRST_10_PAGES
    assert [product.model for product in result.products] == ["ECG-A"]
    assert [heading for heading, _content, _ids in analyzer.extraction_calls] == [
        "第2页产品型号",
        "第1页产品型号",
    ]
    assert len(analyzer.selection_calls) == 1


@pytest.mark.asyncio
async def test_all_priority_candidates_unknown_before_next_window() -> None:
    document = _document()
    document_repository = FakeDocumentRepository(document)
    analysis_repository = FakeAnalysisRepository(document.id)
    parser = FakeParser(
        _ir(20, title_page_numbers=frozenset({1, 2, 3, 15}))
    )

    def select_candidates(
        candidates: list[EvidenceCandidate],
    ) -> CandidateSelectionOutput:
        selected_ids = (
            ("title-1", "title-2", "title-3")
            if candidates[0].block_id == "title-1"
            else ("title-15",)
        )
        return CandidateSelectionOutput(
            selected=[
                SelectedEvidenceCandidate(
                    block_id=block_id,
                    block_type=DocumentBlockType.TITLE,
                )
                for block_id in selected_ids
            ],
            reason="按优先级选择候选",
        )

    analyzer = FakeAnalyzer(
        title_output=_output(ProductScopeDecision.UNKNOWN),
        select=select_candidates,
        extraction_by_heading={
            "第1页产品型号": _output(ProductScopeDecision.UNKNOWN),
            "第2页产品型号": _output(ProductScopeDecision.UNKNOWN),
            "第3页产品型号": _output(ProductScopeDecision.UNKNOWN),
            "第15页产品型号": _output(
                ProductScopeDecision.SINGLE,
                ("ECG-D",),
                ("title-15", "body-15"),
            ),
        },
    )
    handler = RunProductScopeAnalysisHandler(
        document_repository, analysis_repository, parser, analyzer
    )

    result = await handler.execute(analysis_repository.analysis.id)

    assert result.source_stage is ProductScopeAnalysisStage.FIRST_20_PAGES
    assert [heading for heading, _content, _ids in analyzer.extraction_calls] == [
        "第1页产品型号",
        "第2页产品型号",
        "第3页产品型号",
        "第15页产品型号",
    ]


@pytest.mark.asyncio
async def test_first_twenty_uses_only_new_page_window_and_can_complete() -> None:
    document = _document()
    document_repository = FakeDocumentRepository(document)
    analysis_repository = FakeAnalysisRepository(document.id)
    parser = FakeParser(_ir(20))

    def select_new_candidate(
        candidates: list[EvidenceCandidate],
    ) -> CandidateSelectionOutput:
        if candidates[0].block_id == "title-1":
            return _none_selected(candidates)
        candidate = candidates[0]
        return CandidateSelectionOutput(
            selected=[
                SelectedEvidenceCandidate(
                    block_id=candidate.block_id,
                    block_type=candidate.block_type,
                )
            ],
            reason="第15页出现型号汇总",
        )

    analyzer = FakeAnalyzer(
        title_output=_output(ProductScopeDecision.UNKNOWN),
        select=select_new_candidate,
        extraction_by_heading={
            "第15页产品型号": _output(
                ProductScopeDecision.SINGLE,
                ("ECG-C",),
                ("title-15", "body-15"),
            )
        },
    )
    handler = RunProductScopeAnalysisHandler(
        document_repository, analysis_repository, parser, analyzer
    )

    result = await handler.execute(analysis_repository.analysis.id)

    assert result.source_stage is ProductScopeAnalysisStage.FIRST_20_PAGES
    assert [len(candidates) for candidates in analyzer.selection_calls] == [1, 1]
    assert [
        candidate.block_id
        for candidate in analyzer.selection_calls[1]
    ] == ["title-15"]
    assert [product.model for product in result.products] == ["ECG-C"]


@pytest.mark.asyncio
async def test_document_under_ten_pages_goes_directly_to_human_after_full_document() -> None:
    document = _document()
    document_repository = FakeDocumentRepository(document)
    analysis_repository = FakeAnalysisRepository(document.id)
    parser = FakeParser(_ir(8))
    analyzer = FakeAnalyzer(
        title_output=_output(ProductScopeDecision.UNKNOWN),
        select=_none_selected,
    )
    handler = RunProductScopeAnalysisHandler(
        document_repository, analysis_repository, parser, analyzer
    )

    result = await handler.execute(analysis_repository.analysis.id)

    assert result.status is ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW
    assert result.machine_decision is ProductScopeDecision.UNKNOWN
    assert len(analyzer.selection_calls) == 1


def _structural_ir(candidate_count: int) -> DocumentIR:
    pages = tuple(
        DocumentPage(
            document_order=index,
            physical_page_number=None,
            blocks=(
                DocumentBlock(
                    id=f"docx-candidate-{index}",
                    type=(
                        DocumentBlockType.INDEX
                        if index % 2
                        else DocumentBlockType.TITLE
                    ),
                    text=f"DOCX第{index}个结构候选",
                    level=1 if index % 2 == 0 else None,
                    source=DocumentBlockSource(
                        artifact="word/document.xml",
                        locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
                        source_pointer=f"/w:document/w:body/w:p[{index}]",
                    ),
                ),
            ),
        )
        for index in range(1, candidate_count + 1)
    )
    return DocumentIR(
        schema_version="2.0",
        document_id="docx",
        parser_name="python-docx",
        parser_version="1.0",
        parser_backend="ooxml",
        pagination_kind=DocumentPaginationKind.STRUCTURAL,
        pages=pages,
    )


def _structural_ir_with_static_index() -> DocumentIR:
    source = DocumentBlockSource(
        artifact="word/document.xml",
        locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
        source_pointer="/w:document/w:body/w:p[1]",
    )
    return DocumentIR(
        schema_version="2.0",
        document_id="docx-static-index",
        parser_name="python-docx",
        parser_version="1.0",
        parser_backend="ooxml",
        pagination_kind=DocumentPaginationKind.STRUCTURAL,
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    DocumentBlock(
                        id="docx-index-specification",
                        type=DocumentBlockType.INDEX,
                        text="A 产品规格",
                        source=source,
                    ),
                    DocumentBlock(
                        id="docx-title-specification",
                        type=DocumentBlockType.TITLE,
                        text="A 产品规格",
                        level=1,
                        source=source,
                    ),
                    DocumentBlock(
                        id="docx-body-specification",
                        type=DocumentBlockType.TEXT,
                        text="适用型号：iM50、iM60、iM70、iM80。",
                        source=source,
                    ),
                ),
            ),
        ),
    )


@pytest.mark.asyncio
async def test_docx_uses_three_disjoint_ten_candidate_structure_windows() -> None:
    document = replace(
        _document(),
        file_name="ECG产品说明书.docx",
        file_format=DocumentFormat.DOCX,
        object_key="ori-documents/aa/source.docx",
    )
    document_repository = FakeDocumentRepository(document)
    analysis_repository = FakeAnalysisRepository(document.id)
    parser = FakeParser(_structural_ir(31))
    analyzer = FakeAnalyzer(
        title_output=_output(ProductScopeDecision.UNKNOWN),
        select=_none_selected,
    )
    handler = RunProductScopeAnalysisHandler(
        document_repository, analysis_repository, parser, analyzer
    )

    result = await handler.execute(analysis_repository.analysis.id)

    assert result.status is ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW
    assert document_repository.updated_page_count is None
    assert [len(candidates) for candidates in analyzer.selection_calls] == [10, 10, 10]
    assert [
        candidate.block_id
        for candidate in analyzer.selection_calls[0]
    ] == [f"docx-candidate-{index}" for index in range(1, 11)]
    assert [
        candidate.block_id
        for candidate in analyzer.selection_calls[1]
    ] == [f"docx-candidate-{index}" for index in range(11, 21)]
    assert [
        candidate.block_id
        for candidate in analyzer.selection_calls[2]
    ] == [f"docx-candidate-{index}" for index in range(21, 31)]
    assert [
        candidate.block_type
        for candidate in analyzer.selection_calls[0]
    ] == [DocumentBlockType.INDEX, DocumentBlockType.TITLE] * 5
    assert [stage for stage, _ids, _output in analysis_repository.steps] == [
        ProductScopeAnalysisStage.DOCUMENT_TITLE,
        ProductScopeAnalysisStage.FIRST_10_STRUCTURE_UNITS,
        ProductScopeAnalysisStage.FIRST_20_STRUCTURE_UNITS,
        ProductScopeAnalysisStage.FIRST_30_STRUCTURE_UNITS,
    ]


@pytest.mark.asyncio
async def test_docx_static_index_is_sent_to_both_llm_stages() -> None:
    document = replace(
        _document(),
        file_name="ECG产品说明书.docx",
        file_format=DocumentFormat.DOCX,
        object_key="ori-documents/aa/source.docx",
    )
    document_repository = FakeDocumentRepository(document)
    analysis_repository = FakeAnalysisRepository(document.id)
    parser = FakeParser(_structural_ir_with_static_index())

    def select_static_index(
        candidates: list[EvidenceCandidate],
    ) -> CandidateSelectionOutput:
        assert [candidate.block_id for candidate in candidates] == [
            "docx-index-specification",
            "docx-title-specification",
        ]
        return CandidateSelectionOutput(
            selected=[
                SelectedEvidenceCandidate(
                    block_id=candidates[0].block_id,
                    block_type=candidates[0].block_type,
                )
            ],
            reason="目录中的产品规格章节",
        )

    analyzer = FakeAnalyzer(
        title_output=_output(ProductScopeDecision.UNKNOWN),
        select=select_static_index,
        extraction_by_heading={
            "A 产品规格": _output(
                ProductScopeDecision.MULTIPLE,
                ("iM50", "iM60", "iM70", "iM80"),
                (
                    "docx-index-specification",
                    "docx-title-specification",
                    "docx-body-specification",
                ),
            )
        },
    )
    handler = RunProductScopeAnalysisHandler(
        document_repository, analysis_repository, parser, analyzer
    )

    result = await handler.execute(analysis_repository.analysis.id)

    assert result.status is ProductScopeAnalysisStatus.COMPLETED
    assert result.source_stage is ProductScopeAnalysisStage.FIRST_10_STRUCTURE_UNITS
    assert analyzer.extraction_calls == [
        (
            "A 产品规格",
            "适用型号：iM50、iM60、iM70、iM80。",
            (
                "docx-index-specification",
                "docx-title-specification",
                "docx-body-specification",
            ),
        )
    ]


@pytest.mark.asyncio
async def test_unresolved_static_index_is_logged_without_calling_extraction_llm(
    caplog: pytest.LogCaptureFixture,
) -> None:
    document = replace(
        _document(),
        file_name="ECG产品说明书.docx",
        file_format=DocumentFormat.DOCX,
        object_key="ori-documents/aa/source.docx",
    )
    document_repository = FakeDocumentRepository(document)
    analysis_repository = FakeAnalysisRepository(document.id)
    resolved_ir = _structural_ir_with_static_index()
    index_block = resolved_ir.pages[0].blocks[0].model_copy(
        update={"text": "不存在的目录标题"}
    )
    unresolved_ir = resolved_ir.model_copy(
        update={
            "pages": (
                resolved_ir.pages[0].model_copy(
                    update={
                        "blocks": (
                            index_block,
                            *resolved_ir.pages[0].blocks[1:],
                        )
                    }
                ),
            )
        }
    )
    parser = FakeParser(unresolved_ir)

    def select_unresolved_index(
        candidates: list[EvidenceCandidate],
    ) -> CandidateSelectionOutput:
        return CandidateSelectionOutput(
            selected=[
                SelectedEvidenceCandidate(
                    block_id=candidates[0].block_id,
                    block_type=candidates[0].block_type,
                )
            ],
            reason="测试无法定位的目录",
        )

    analyzer = FakeAnalyzer(
        title_output=_output(ProductScopeDecision.UNKNOWN),
        select=select_unresolved_index,
    )
    handler = RunProductScopeAnalysisHandler(
        document_repository, analysis_repository, parser, analyzer
    )
    caplog.set_level(
        "WARNING",
        logger="app.application.classify_product_document_scope",
    )

    result = await handler.execute(analysis_repository.analysis.id)

    assert result.status is ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW
    assert analyzer.extraction_calls == []
    warning = next(
        record
        for record in caplog.records
        if record.message == "Skipped unresolved product scope evidence"
    )
    assert warning.block_id == "docx-index-specification"
    assert warning.error_type == "ValueError"
