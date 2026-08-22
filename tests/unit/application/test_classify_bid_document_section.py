from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from app.agents.bid_document_section_output_schemas import (
    BidDocumentSectionSelectionOutput,
)
from app.application.classify_bid_document_section import (
    BidDocumentSectionExecutionError,
    RunBidDocumentSectionAnalysisHandler,
)
from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.business.bid_parsing.tender_section_catalog import (
    TenderSectionCatalogExtractor,
)
from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.bid_document_section import (
    BidDocumentSectionAnalysis,
    BidDocumentSectionAnalysisStatus,
    BidDocumentSectionFailureStage,
    TenderTopLevelSection,
)
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPaginationKind,
    DocumentPage,
)
from app.domain.ori_document import DocumentFormat
from app.infrastructure.llm.deepseek_bid_document_section_selector import (
    TenderSectionPromptTooLargeError,
)


NOW = datetime(2026, 8, 21, 5, 0, tzinfo=UTC)
DOCUMENT_ID = uuid4()
ANALYSIS_ID = uuid4()
KNOWN_LATE_FALSE_INDEX_IDENTIFIERS = frozenset({"2.17", "2.18"})


def _document(
    document_type: BidDocumentType = BidDocumentType.TENDER_DOCUMENT,
    file_format: DocumentFormat = DocumentFormat.PDF,
) -> BidDocument:
    suffix = ".pdf" if file_format is DocumentFormat.PDF else ".docx"
    return BidDocument(
        id=DOCUMENT_ID,
        file_name=f"招标文件{suffix}",
        file_format=file_format,
        file_hash="a" * 64,
        version=1,
        upload_date=NOW,
        page_count=None,
        object_key=f"bid-documents/aa/source{suffix}",
        document_type=document_type,
    )


def _analysis() -> BidDocumentSectionAnalysis:
    return BidDocumentSectionAnalysis(
        id=ANALYSIS_ID,
        document_id=DOCUMENT_ID,
        status=BidDocumentSectionAnalysisStatus.QUEUED,
        version=1,
        attempt_count=0,
        created_at=NOW,
        updated_at=NOW,
    )


def _artifacts(
    *,
    with_index: bool = True,
    body_title_text: str = "招标文件正文",
) -> ParsedDocumentArtifacts:
    block_text = (
        "第一章 投标邀请 1\n"
        "第二章 投标人须知 5\n"
        "第三章 招标内容与技术要求 12"
        if with_index
        else body_title_text
    )
    block = DocumentBlock(
        id="index-1" if with_index else "title-1",
        type=DocumentBlockType.INDEX if with_index else DocumentBlockType.TITLE,
        text=block_text,
        level=1,
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer="/0",
        ),
    )
    document_ir = DocumentIR(
        schema_version="2.0",
        document_id=str(DOCUMENT_ID),
        parser_name="MinerU",
        parser_version="3.4.4",
        parser_backend="pipeline",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(block,),
            ),
        ),
    )
    return ParsedDocumentArtifacts(
        document_ir=document_ir,
        middle_json_object_key="bid-section/middle.json",
        content_list_object_key="bid-section/content_list.json",
        document_ir_object_key="bid-section/document_ir.json",
    )


def _artifacts_with_late_pdf_index_and_body_titles() -> ParsedDocumentArtifacts:
    """构造前部正文标题和第十四页 MinerU 假目录并存的 PDF 解析产物。"""
    title_block = DocumentBlock(
        id="front-body-titles",
        type=DocumentBlockType.TITLE,
        text="第一章 投标邀请\n第二章 招标内容与技术要求",
        level=1,
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer="/0",
        ),
    )
    false_index_block = DocumentBlock(
        id="false-index-page-14",
        type=DocumentBlockType.INDEX,
        text=(
            "2.17 存储带反应曲线的样本结果≥5,000个、错误记录≥20,000条,"
            "样本储存≥10,000个。\n"
            "2.18 实时显示样本检测剩余时间。"
        ),
        source=DocumentBlockSource(
            artifact="middle.json",
            source_pointer="/pdf_info/13/para_blocks/0",
            mineru_page_idx=13,
        ),
    )
    document_ir = DocumentIR(
        schema_version="2.0",
        document_id=str(DOCUMENT_ID),
        parser_name="MinerU",
        parser_version="official-api-v4",
        parser_backend="pipeline",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(title_block,),
            ),
            DocumentPage(
                document_order=14,
                physical_page_number=14,
                blocks=(false_index_block,),
            ),
        ),
    )
    return ParsedDocumentArtifacts(
        document_ir=document_ir,
        middle_json_object_key="bid-section/middle.json",
        content_list_object_key="bid-section/content_list.json",
        document_ir_object_key="bid-section/document_ir.json",
    )


def _artifacts_with_hierarchical_body_titles() -> ParsedDocumentArtifacts:
    """构造按文档顺序混合允许语义编号与普通数字编号的 TITLE。"""
    blocks = (
        DocumentBlock(
            id="title-1",
            type=DocumentBlockType.TITLE,
            text="第一章 投标邀请",
            level=1,
            source=DocumentBlockSource(
                artifact="content_list.json",
                source_pointer="/0",
            ),
        ),
        DocumentBlock(
            id="title-1-1",
            type=DocumentBlockType.TITLE,
            text="第一节 项目概况",
            level=2,
            source=DocumentBlockSource(
                artifact="content_list.json",
                source_pointer="/1",
            ),
        ),
        DocumentBlock(
            id="title-1-1-1",
            type=DocumentBlockType.TITLE,
            text="1.1.1 设备技术参数",
            level=3,
            source=DocumentBlockSource(
                artifact="content_list.json",
                source_pointer="/2",
            ),
        ),
        DocumentBlock(
            id="title-2",
            type=DocumentBlockType.TITLE,
            text="第二部分 合同条款",
            level=1,
            source=DocumentBlockSource(
                artifact="content_list.json",
                source_pointer="/3",
            ),
        ),
    )
    document_ir = DocumentIR(
        schema_version="2.0",
        document_id=str(DOCUMENT_ID),
        parser_name="python-docx",
        parser_version="1.0",
        parser_backend="ooxml",
        pagination_kind=DocumentPaginationKind.STRUCTURAL,
        pages=(DocumentPage(document_order=1, blocks=blocks),),
    )
    return ParsedDocumentArtifacts(
        document_ir=document_ir,
        middle_json_object_key="bid-section/middle.json",
        content_list_object_key="bid-section/content_list.json",
        document_ir_object_key="bid-section/document_ir.json",
    )


class FakeDocumentRepository:
    def __init__(self, document: BidDocument | None = None) -> None:
        self.document = document or _document()
        self.page_count_updates: list[tuple[UUID, int | None]] = []

    async def get_by_id(self, document_id: UUID) -> BidDocument | None:
        return self.document if self.document.id == document_id else None

    async def update_page_count(
        self,
        document_id: UUID,
        page_count: int | None,
    ) -> BidDocument:
        self.page_count_updates.append((document_id, page_count))
        return self.document


class FakeAnalysisRepository:
    def __init__(self) -> None:
        self.analysis = _analysis()
        self.statuses: list[BidDocumentSectionAnalysisStatus] = []
        self.saved_candidates: tuple[TenderTopLevelSection, ...] = ()
        self.completed_identifier: str | None = None
        self.human_reviewed = False

    async def get_by_id(self, analysis_id: UUID) -> BidDocumentSectionAnalysis | None:
        return self.analysis if analysis_id == self.analysis.id else None

    async def set_status(
        self,
        analysis_id: UUID,
        status: BidDocumentSectionAnalysisStatus,
    ) -> BidDocumentSectionAnalysis:
        self.statuses.append(status)
        self.analysis = self.analysis.model_copy(update={"status": status})
        return self.analysis

    async def save_parse_artifacts(
        self,
        analysis_id: UUID,
        artifacts: ParsedDocumentArtifacts,
    ) -> BidDocumentSectionAnalysis:
        self.analysis = self.analysis.model_copy(
            update={
                "page_count": artifacts.document_ir.page_count,
                "document_ir_object_key": artifacts.document_ir_object_key,
            }
        )
        return self.analysis

    async def save_candidates(
        self,
        analysis_id: UUID,
        candidates: tuple[TenderTopLevelSection, ...],
    ) -> BidDocumentSectionAnalysis:
        self.saved_candidates = candidates
        self.analysis = self.analysis.model_copy(update={"candidates": candidates})
        return self.analysis

    async def complete(
        self,
        analysis_id: UUID,
        section_identifier: str,
        *,
        model_name: str,
        prompt_version: str,
    ) -> BidDocumentSectionAnalysis:
        self.completed_identifier = section_identifier
        self.analysis = self.analysis.model_copy(
            update={
                "status": BidDocumentSectionAnalysisStatus.COMPLETED,
                "selected_section_identifier": section_identifier,
                "llm_model_name": model_name,
                "prompt_version": prompt_version,
            }
        )
        return self.analysis

    async def require_human_review(
        self,
        analysis_id: UUID,
    ) -> BidDocumentSectionAnalysis:
        self.human_reviewed = True
        self.analysis = self.analysis.model_copy(
            update={"status": BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW}
        )
        return self.analysis


class FakeParser:
    def __init__(
        self,
        artifacts: ParsedDocumentArtifacts | None = None,
        error: Exception | None = None,
    ) -> None:
        self.artifacts = artifacts or _artifacts()
        self.error = error

    async def parse(self, document: BidDocument) -> ParsedDocumentArtifacts:
        if self.error is not None:
            raise self.error
        return self.artifacts


class FakeSelector:
    model_name = "deepseek-test"

    def __init__(self, identifier: str = "第三章", error: Exception | None = None) -> None:
        self.identifier = identifier
        self.error = error
        self.calls: list[tuple[TenderTopLevelSection, ...]] = []

    async def select_section(
        self,
        sections: tuple[TenderTopLevelSection, ...],
    ) -> BidDocumentSectionSelectionOutput:
        self.calls.append(sections)
        if self.error is not None:
            raise self.error
        return BidDocumentSectionSelectionOutput(
            section_identifier=self.identifier
        )


class FakeDocxDirectoryFallback:
    def __init__(
        self,
        candidates: tuple[TenderTopLevelSection, ...] = (),
        error: Exception | None = None,
    ) -> None:
        self.candidates = candidates
        self.error = error
        self.calls: list[BidDocument] = []

    async def extract(
        self,
        document: BidDocument,
    ) -> tuple[TenderTopLevelSection, ...]:
        self.calls.append(document)
        if self.error is not None:
            raise self.error
        return self.candidates


class FailingBodyCatalogExtractor(TenderSectionCatalogExtractor):
    """让主目录返回空，并在正文标题兜底阶段触发指定技术异常。"""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def extract(self, document: DocumentIR) -> tuple[TenderTopLevelSection, ...]:
        return ()

    def extract_body_titles(
        self,
        document: DocumentIR,
    ) -> tuple[TenderTopLevelSection, ...]:
        raise self.error


class DirectoryCatalogWithForbiddenTitleFallback(TenderSectionCatalogExtractor):
    """返回真实目录，并在错误调用 TITLE 兜底时立即暴露调用顺序缺陷。"""

    def extract(
        self,
        document: DocumentIR,
    ) -> tuple[TenderTopLevelSection, ...]:
        del document
        return (
            TenderTopLevelSection(
                identifier="第一章",
                title="招标内容与技术要求",
                source_block_id="index-1",
            ),
        )

    def extract_body_titles(
        self,
        document: DocumentIR,
    ) -> tuple[TenderTopLevelSection, ...]:
        del document
        raise AssertionError("真实目录非空时不得提取 TITLE")


@pytest.mark.asyncio
async def test_run_parses_catalog_selects_and_persists_exact_identifier() -> None:
    documents = FakeDocumentRepository()
    analyses = FakeAnalysisRepository()
    selector = FakeSelector()
    handler = RunBidDocumentSectionAnalysisHandler(
        documents,
        analyses,
        FakeParser(),
        selector,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.COMPLETED
    assert result.selected_section_identifier == "第三章"
    assert analyses.statuses == [
        BidDocumentSectionAnalysisStatus.PARSING,
        BidDocumentSectionAnalysisStatus.SELECTING,
    ]
    assert [section.identifier for section in selector.calls[0]] == [
        "第一章",
        "第二章",
        "第三章",
    ]
    assert documents.page_count_updates == [(DOCUMENT_ID, 1)]


@pytest.mark.asyncio
async def test_missing_directory_requires_human_review_without_llm() -> None:
    analyses = FakeAnalysisRepository()
    selector = FakeSelector()
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(),
        analyses,
        FakeParser(_artifacts(with_index=False)),
        selector,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW
    assert analyses.saved_candidates == ()
    assert selector.calls == []


@pytest.mark.asyncio
async def test_pdf_empty_primary_catalog_uses_numbered_body_titles() -> None:
    analyses = FakeAnalysisRepository()
    selector = FakeSelector(identifier="第二章")
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(),
        analyses,
        FakeParser(
            _artifacts(
                with_index=False,
                body_title_text=(
                    "第一章 投标邀请\n"
                    "第二章 招标内容与技术要求"
                ),
            )
        ),
        selector,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.COMPLETED
    assert result.selected_section_identifier == "第二章"
    assert [section.identifier for section in analyses.saved_candidates] == [
        "第一章",
        "第二章",
    ]
    assert selector.calls == [analyses.saved_candidates]


@pytest.mark.asyncio
async def test_pdf_ignores_late_index_and_uses_numbered_body_titles() -> None:
    analyses = FakeAnalysisRepository()
    selector = FakeSelector(identifier="第二章")
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(),
        analyses,
        FakeParser(_artifacts_with_late_pdf_index_and_body_titles()),
        selector,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.COMPLETED
    assert result.selected_section_identifier == "第二章"
    assert [section.identifier for section in analyses.saved_candidates] == [
        "第一章",
        "第二章",
    ]
    assert all(
        section.identifier not in KNOWN_LATE_FALSE_INDEX_IDENTIFIERS
        for section in analyses.saved_candidates
    )
    assert selector.calls == [analyses.saved_candidates]


@pytest.mark.asyncio
async def test_docx_empty_primary_catalog_uses_local_directory_fallback() -> None:
    fallback_candidates = (
        TenderTopLevelSection(
            identifier="第一章",
            title="投标邀请",
            source_block_id="/w:document[1]/w:body[1]/w:p[3]",
        ),
        TenderTopLevelSection(
            identifier="第二章",
            title="招标内容与技术要求",
            source_block_id="/w:document[1]/w:body[1]/w:p[4]",
        ),
    )
    document = _document(file_format=DocumentFormat.DOCX)
    fallback = FakeDocxDirectoryFallback(fallback_candidates)
    analyses = FakeAnalysisRepository()
    selector = FakeSelector(identifier="第二章")
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(document),
        analyses,
        FakeParser(_artifacts(with_index=False)),
        selector,
        docx_directory_fallback=fallback,
        catalog_extractor=FailingBodyCatalogExtractor(
            AssertionError("DOCX 目录兜底非空时不得提取 TITLE")
        ),
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.COMPLETED
    assert result.selected_section_identifier == "第二章"
    assert fallback.calls == [document]
    assert analyses.saved_candidates == fallback_candidates
    assert selector.calls == [fallback_candidates]


@pytest.mark.asyncio
async def test_docx_empty_local_fallback_uses_numbered_body_titles() -> None:
    document = _document(file_format=DocumentFormat.DOCX)
    fallback = FakeDocxDirectoryFallback()
    analyses = FakeAnalysisRepository()
    selector = FakeSelector(identifier="第二章")
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(document),
        analyses,
        FakeParser(
            _artifacts(
                with_index=False,
                body_title_text=(
                    "第一章 投标邀请\n"
                    "第二章 采购需求与技术参数"
                ),
            )
        ),
        selector,
        docx_directory_fallback=fallback,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.COMPLETED
    assert result.selected_section_identifier == "第二章"
    assert fallback.calls == [document]
    assert selector.calls == [analyses.saved_candidates]
    assert [section.title for section in analyses.saved_candidates] == [
        "投标邀请",
        "采购需求与技术参数",
    ]


@pytest.mark.asyncio
async def test_docx_body_fallback_sends_only_allowed_semantic_titles_to_llm() -> None:
    document = _document(file_format=DocumentFormat.DOCX)
    fallback = FakeDocxDirectoryFallback()
    analyses = FakeAnalysisRepository()
    selector = FakeSelector(identifier="第一节")
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(document),
        analyses,
        FakeParser(_artifacts_with_hierarchical_body_titles()),
        selector,
        docx_directory_fallback=fallback,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.COMPLETED
    assert result.selected_section_identifier == "第一节"
    assert fallback.calls == [document]
    assert [section.identifier for section in analyses.saved_candidates] == [
        "第一章",
        "第一节",
        "第二部分",
    ]
    assert selector.calls == [analyses.saved_candidates]


@pytest.mark.asyncio
async def test_pdf_body_fallback_sends_all_allowed_semantic_titles_to_llm() -> None:
    analyses = FakeAnalysisRepository()
    selector = FakeSelector(identifier="第二章")
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(),
        analyses,
        FakeParser(_artifacts_with_hierarchical_body_titles()),
        selector,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.COMPLETED
    assert [section.identifier for section in analyses.saved_candidates] == [
        "第一章",
        "第一节",
        "第二部分",
    ]
    assert selector.calls == [analyses.saved_candidates]


@pytest.mark.asyncio
async def test_existing_directory_never_extracts_title_candidates() -> None:
    """文档已有真实目录时，TITLE 即使匹配也不得进入提取或 LLM 输入。"""
    analyses = FakeAnalysisRepository()
    selector = FakeSelector(identifier="第一章")
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(),
        analyses,
        FakeParser(_artifacts_with_hierarchical_body_titles()),
        selector,
        catalog_extractor=DirectoryCatalogWithForbiddenTitleFallback(),
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.COMPLETED
    assert [section.identifier for section in analyses.saved_candidates] == ["第一章"]
    assert selector.calls == [analyses.saved_candidates]


@pytest.mark.asyncio
async def test_docx_primary_catalog_success_does_not_call_fallback() -> None:
    document = _document(file_format=DocumentFormat.DOCX)
    fallback = FakeDocxDirectoryFallback(
        error=AssertionError("fallback must not be called")
    )
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(document),
        FakeAnalysisRepository(),
        FakeParser(),
        FakeSelector(),
        docx_directory_fallback=fallback,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.COMPLETED
    assert fallback.calls == []


@pytest.mark.asyncio
async def test_pdf_empty_catalog_never_calls_docx_fallback() -> None:
    fallback = FakeDocxDirectoryFallback(
        error=AssertionError("PDF must not use DOCX fallback")
    )
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(),
        FakeAnalysisRepository(),
        FakeParser(_artifacts(with_index=False)),
        FakeSelector(),
        docx_directory_fallback=fallback,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW
    assert fallback.calls == []


@pytest.mark.asyncio
async def test_docx_fallback_failure_is_sanitized_as_directory_failure() -> None:
    document = _document(file_format=DocumentFormat.DOCX)
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(document),
        FakeAnalysisRepository(),
        FakeParser(_artifacts(with_index=False)),
        FakeSelector(),
        docx_directory_fallback=FakeDocxDirectoryFallback(
            error=TimeoutError("sensitive local storage detail")
        ),
    )

    with pytest.raises(BidDocumentSectionExecutionError) as captured:
        await handler.execute(ANALYSIS_ID)

    assert captured.value.stage is BidDocumentSectionFailureStage.DIRECTORY
    assert captured.value.error_code == "TimeoutError"
    assert "sensitive" not in str(captured.value)


@pytest.mark.asyncio
async def test_docx_empty_fallback_requires_human_review_without_llm() -> None:
    document = _document(file_format=DocumentFormat.DOCX)
    fallback = FakeDocxDirectoryFallback()
    selector = FakeSelector()
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(document),
        FakeAnalysisRepository(),
        FakeParser(_artifacts(with_index=False)),
        selector,
        docx_directory_fallback=fallback,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW
    assert fallback.calls == [document]
    assert selector.calls == []


@pytest.mark.asyncio
async def test_body_title_fallback_failure_is_sanitized_as_directory_failure() -> None:
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(),
        FakeAnalysisRepository(),
        FakeParser(_artifacts(with_index=False)),
        FakeSelector(),
        catalog_extractor=FailingBodyCatalogExtractor(
            TimeoutError("sensitive parsed body detail")
        ),
    )

    with pytest.raises(BidDocumentSectionExecutionError) as captured:
        await handler.execute(ANALYSIS_ID)

    assert captured.value.stage is BidDocumentSectionFailureStage.DIRECTORY
    assert captured.value.error_code == "TimeoutError"
    assert "sensitive" not in str(captured.value)


@pytest.mark.asyncio
async def test_docx_llm_unknown_does_not_retry_with_fallback() -> None:
    document = _document(file_format=DocumentFormat.DOCX)
    fallback = FakeDocxDirectoryFallback(
        error=AssertionError("fallback must not run after LLM selection")
    )
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(document),
        FakeAnalysisRepository(),
        FakeParser(),
        FakeSelector("UNKNOWN"),
        docx_directory_fallback=fallback,
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW
    assert fallback.calls == []


@pytest.mark.asyncio
async def test_llm_unknown_requires_human_review() -> None:
    analyses = FakeAnalysisRepository()
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(),
        analyses,
        FakeParser(),
        FakeSelector("UNKNOWN"),
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW
    assert result.selected_section_identifier is None


@pytest.mark.asyncio
async def test_oversized_complete_catalog_is_business_unknown_not_technical_failure() -> None:
    analyses = FakeAnalysisRepository()
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(),
        analyses,
        FakeParser(),
        FakeSelector(error=TenderSectionPromptTooLargeError("too large")),
    )

    result = await handler.execute(ANALYSIS_ID)

    assert result.status is BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW


@pytest.mark.asyncio
async def test_parser_failure_is_wrapped_with_sanitized_stage_and_code() -> None:
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(),
        FakeAnalysisRepository(),
        FakeParser(error=TimeoutError("sensitive upstream detail")),
        FakeSelector(),
    )

    with pytest.raises(BidDocumentSectionExecutionError) as captured:
        await handler.execute(ANALYSIS_ID)

    assert captured.value.stage is BidDocumentSectionFailureStage.PARSER
    assert captured.value.error_code == "TimeoutError"
    assert "sensitive" not in str(captured.value)


@pytest.mark.asyncio
async def test_device_parameter_document_cannot_run_tender_analysis() -> None:
    handler = RunBidDocumentSectionAnalysisHandler(
        FakeDocumentRepository(_document(BidDocumentType.DEVICE_PARAMETER_DOCUMENT)),
        FakeAnalysisRepository(),
        FakeParser(),
        FakeSelector(),
    )

    with pytest.raises(ValueError, match="TENDER_DOCUMENT"):
        await handler.execute(ANALYSIS_ID)
