from __future__ import annotations

import logging
from pathlib import PurePath
from uuid import UUID

from app.agents.product_scope_output_schemas import (
    EvidenceCandidate,
    ProductExtractionOutput,
)
from app.application.ports.document_parser import DocumentParser
from app.application.ports.ori_document_repository import OriDocumentRepository
from app.application.ports.product_scope_analysis_repository import (
    ProductScopeAnalysisRepository,
)
from app.application.ports.product_scope_analyzer import ProductScopeAnalyzer
from app.business.product_parsing.scope_evidence_builder import ScopeEvidenceBuilder
from app.domain.document_ir import DocumentBlockType, DocumentPaginationKind
from app.domain.product_document_scope import (
    ProductScopeAnalysis,
    ProductScopeAnalysisStage,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)
from app.shared.exceptions import InvalidProductScopeReviewError


FIRST_ANALYSIS_PAGE_NUMBER = 1
FIRST_ANALYSIS_PAGE_LIMIT = 10
SECOND_ANALYSIS_PAGE_NUMBER = FIRST_ANALYSIS_PAGE_LIMIT + 1
SECOND_ANALYSIS_PAGE_LIMIT = 20
FIRST_STRUCTURE_NUMBER = 1
FIRST_STRUCTURE_LIMIT = 10
SECOND_STRUCTURE_NUMBER = FIRST_STRUCTURE_LIMIT + 1
SECOND_STRUCTURE_LIMIT = 20
THIRD_STRUCTURE_NUMBER = SECOND_STRUCTURE_LIMIT + 1
THIRD_STRUCTURE_LIMIT = 30
DOCUMENT_TITLE_EVIDENCE_ID = "document-title"
LOGGER = logging.getLogger(__name__)


class ProductDocumentNotFoundError(Exception):
    """请求的原始产品文档不存在。"""


class ProductScopeAnalysisNotFoundError(Exception):
    """请求的产品范围分析不存在。"""


class StartProductScopeAnalysisHandler:
    """为已上传文档幂等创建后台分析任务。"""

    def __init__(
        self,
        document_repository: OriDocumentRepository,
        analysis_repository: ProductScopeAnalysisRepository,
    ) -> None:
        self._document_repository = document_repository
        self._analysis_repository = analysis_repository

    async def execute(self, document_id: UUID) -> ProductScopeAnalysis:
        document = await self._document_repository.get_by_id(document_id)
        if document is None:
            raise ProductDocumentNotFoundError("Product document does not exist")
        return await self._analysis_repository.create_or_get(document_id)


class RunProductScopeAnalysisHandler:
    """按标题及文档格式对应的证据窗口执行一个分析任务。"""

    def __init__(
        self,
        document_repository: OriDocumentRepository,
        analysis_repository: ProductScopeAnalysisRepository,
        parser: DocumentParser,
        analyzer: ProductScopeAnalyzer,
    ) -> None:
        self._document_repository = document_repository
        self._analysis_repository = analysis_repository
        self._parser = parser
        self._analyzer = analyzer

    async def execute(self, analysis_id: UUID) -> ProductScopeAnalysis:
        analysis = await self._analysis_repository.get_by_id(analysis_id)
        if analysis is None:
            raise ProductScopeAnalysisNotFoundError("Analysis does not exist")
        document = await self._document_repository.get_by_id(analysis.document_id)
        if document is None:
            raise ProductDocumentNotFoundError("Product document does not exist")

        await self._analysis_repository.set_status(
            analysis_id, ProductScopeAnalysisStatus.TITLE_ANALYZING
        )
        title = self._title_from_file_name(document.file_name)
        title_output = await self._analyzer.judge_document_title(title)
        await self._analysis_repository.record_step(
            analysis_id,
            ProductScopeAnalysisStage.DOCUMENT_TITLE,
            [DOCUMENT_TITLE_EVIDENCE_ID],
            title_output,
        )
        if self._is_conclusive(title_output):
            return await self._analysis_repository.complete(
                analysis_id,
                ProductScopeAnalysisStage.DOCUMENT_TITLE,
                title_output,
            )

        await self._analysis_repository.set_status(
            analysis_id, ProductScopeAnalysisStatus.PARSING
        )
        artifacts = await self._parser.parse(document)
        await self._analysis_repository.save_parse_artifacts(analysis_id, artifacts)
        await self._document_repository.update_page_count(
            document.id, artifacts.document_ir.page_count
        )
        evidence_builder = ScopeEvidenceBuilder(artifacts.document_ir)
        if artifacts.document_ir.pagination_kind is DocumentPaginationKind.PHYSICAL:
            return await self._run_physical_page_windows(
                analysis_id,
                artifacts.document_ir.page_count,
                evidence_builder,
            )
        return await self._run_structural_windows(analysis_id, evidence_builder)

    async def _run_physical_page_windows(
        self,
        analysis_id: UUID,
        page_count: int | None,
        evidence_builder: ScopeEvidenceBuilder,
    ) -> ProductScopeAnalysis:
        if page_count is None:
            raise ValueError("physical pagination must provide a page count")

        first_output = await self._analyze_page_window(
            analysis_id=analysis_id,
            evidence_builder=evidence_builder,
            first_page_number=FIRST_ANALYSIS_PAGE_NUMBER,
            last_page_number=FIRST_ANALYSIS_PAGE_LIMIT,
            stage=ProductScopeAnalysisStage.FIRST_10_PAGES,
            status=ProductScopeAnalysisStatus.FIRST_10_ANALYZING,
        )
        if self._is_conclusive(first_output):
            return await self._analysis_repository.complete(
                analysis_id,
                ProductScopeAnalysisStage.FIRST_10_PAGES,
                first_output,
            )

        if page_count <= FIRST_ANALYSIS_PAGE_LIMIT:
            return await self._analysis_repository.require_human_review(analysis_id)

        second_output = await self._analyze_page_window(
            analysis_id=analysis_id,
            evidence_builder=evidence_builder,
            first_page_number=SECOND_ANALYSIS_PAGE_NUMBER,
            last_page_number=SECOND_ANALYSIS_PAGE_LIMIT,
            stage=ProductScopeAnalysisStage.FIRST_20_PAGES,
            status=ProductScopeAnalysisStatus.FIRST_20_ANALYZING,
        )
        if self._is_conclusive(second_output):
            return await self._analysis_repository.complete(
                analysis_id,
                ProductScopeAnalysisStage.FIRST_20_PAGES,
                second_output,
            )
        return await self._analysis_repository.require_human_review(analysis_id)

    async def _run_structural_windows(
        self,
        analysis_id: UUID,
        evidence_builder: ScopeEvidenceBuilder,
    ) -> ProductScopeAnalysis:
        windows = (
            (
                FIRST_STRUCTURE_NUMBER,
                FIRST_STRUCTURE_LIMIT,
                ProductScopeAnalysisStage.FIRST_10_STRUCTURE_UNITS,
                ProductScopeAnalysisStatus.FIRST_10_STRUCTURE_ANALYZING,
            ),
            (
                SECOND_STRUCTURE_NUMBER,
                SECOND_STRUCTURE_LIMIT,
                ProductScopeAnalysisStage.FIRST_20_STRUCTURE_UNITS,
                ProductScopeAnalysisStatus.FIRST_20_STRUCTURE_ANALYZING,
            ),
            (
                THIRD_STRUCTURE_NUMBER,
                THIRD_STRUCTURE_LIMIT,
                ProductScopeAnalysisStage.FIRST_30_STRUCTURE_UNITS,
                ProductScopeAnalysisStatus.FIRST_30_STRUCTURE_ANALYZING,
            ),
        )
        for first_structure_number, last_structure_number, stage, status in windows:
            output = await self._analyze_structural_window(
                analysis_id=analysis_id,
                evidence_builder=evidence_builder,
                first_structure_number=first_structure_number,
                last_structure_number=last_structure_number,
                stage=stage,
                status=status,
            )
            if self._is_conclusive(output):
                return await self._analysis_repository.complete(
                    analysis_id,
                    stage,
                    output,
                )
            if not evidence_builder.has_more_structural_candidates(
                last_structure_number
            ):
                return await self._analysis_repository.require_human_review(analysis_id)
        return await self._analysis_repository.require_human_review(analysis_id)

    async def _analyze_page_window(
        self,
        *,
        analysis_id: UUID,
        evidence_builder: ScopeEvidenceBuilder,
        first_page_number: int,
        last_page_number: int,
        stage: ProductScopeAnalysisStage,
        status: ProductScopeAnalysisStatus,
    ) -> ProductExtractionOutput:
        await self._analysis_repository.set_status(analysis_id, status)
        candidates = evidence_builder.collect_candidates(
            first_page_number=first_page_number,
            last_page_number=last_page_number,
        )
        return await self._analyze_candidates(
            analysis_id=analysis_id,
            stage=stage,
            candidates=candidates,
            empty_reason="指定页面窗口没有标题或目录候选",
            evidence_builder=evidence_builder,
        )

    async def _analyze_structural_window(
        self,
        *,
        analysis_id: UUID,
        evidence_builder: ScopeEvidenceBuilder,
        first_structure_number: int,
        last_structure_number: int,
        stage: ProductScopeAnalysisStage,
        status: ProductScopeAnalysisStatus,
    ) -> ProductExtractionOutput:
        await self._analysis_repository.set_status(analysis_id, status)
        candidates = evidence_builder.collect_candidates_for_structure_range(
            first_structure_number=first_structure_number,
            last_structure_number=last_structure_number,
        )
        return await self._analyze_candidates(
            analysis_id=analysis_id,
            stage=stage,
            candidates=candidates,
            empty_reason="指定结构窗口没有标题或目录候选",
            evidence_builder=evidence_builder,
        )

    async def _analyze_candidates(
        self,
        *,
        analysis_id: UUID,
        evidence_builder: ScopeEvidenceBuilder,
        candidates: list[EvidenceCandidate],
        stage: ProductScopeAnalysisStage,
        empty_reason: str,
    ) -> ProductExtractionOutput:
        if not candidates:
            output = self._unknown(empty_reason)
            await self._analysis_repository.record_step(
                analysis_id, stage, [], output
            )
            return output

        selection = await self._analyzer.select_evidence_candidates(candidates)
        allowed = {
            (candidate.block_id, candidate.block_type) for candidate in candidates
        }
        selected = [
            candidate
            for candidate in selection.selected
            if (candidate.block_id, candidate.block_type) in allowed
        ]
        if len(selected) != len(selection.selected):
            raise ValueError("LLM selected an evidence candidate outside the whitelist")

        for candidate in selected:
            try:
                evidence = (
                    evidence_builder.build_title_evidence(candidate.block_id)
                    if candidate.block_type is DocumentBlockType.TITLE
                    else evidence_builder.build_index_evidence(candidate.block_id)
                )
            except ValueError as error:
                # 页码或 DOCX 静态目录目标不确定都属于证据不足；日志只记录
                # 内部块 ID 与异常类型，不暴露原始文档文本。
                LOGGER.warning(
                    "Skipped unresolved product scope evidence",
                    extra={
                        "analysis_id": str(analysis_id),
                        "block_id": candidate.block_id,
                        "error_type": type(error).__name__,
                    },
                )
                continue
            output = await self._analyzer.extract_product_identities(
                heading=evidence.heading,
                content=evidence.content,
                block_ids=evidence.block_ids,
            )
            # selected 已按 LLM 给出的优先级排列。首个包含具体产品的结论
            # 直接结束当前窗口和整个分析，不再发送低优先级候选的正文。
            if self._is_conclusive(output):
                await self._analysis_repository.record_step(
                    analysis_id,
                    stage,
                    [candidate.block_id for candidate in selected],
                    output,
                )
                return output
        output = self._unknown("选中证据无法确定产品数量")
        await self._analysis_repository.record_step(
            analysis_id,
            stage,
            [candidate.block_id for candidate in selected],
            output,
        )
        return output

    @staticmethod
    def _title_from_file_name(file_name: str) -> str:
        suffix = PurePath(file_name).suffix
        return file_name[: -len(suffix)] if suffix else file_name

    @staticmethod
    def _is_conclusive(output: ProductExtractionOutput) -> bool:
        return output.decision is not ProductScopeDecision.UNKNOWN

    @staticmethod
    def _unknown(reason: str) -> ProductExtractionOutput:
        return ProductExtractionOutput(
            decision=ProductScopeDecision.UNKNOWN,
            products=[],
            evidence_block_ids=[],
            reason=reason,
        )


class ReviewProductScopeAnalysisHandler:
    """在机器无法判断时保存人工最终结论。"""

    def __init__(self, repository: ProductScopeAnalysisRepository) -> None:
        self._repository = repository

    async def execute(
        self,
        *,
        analysis_id: UUID,
        expected_version: int,
        output: ProductExtractionOutput,
    ) -> ProductScopeAnalysis:
        if output.decision is ProductScopeDecision.UNKNOWN:
            raise InvalidProductScopeReviewError(
                "Human review must make a SINGLE or MULTIPLE decision"
            )
        analysis = await self._repository.get_by_id(analysis_id)
        if analysis is None:
            raise ProductScopeAnalysisNotFoundError("Analysis does not exist")
        if analysis.status is not ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW:
            raise InvalidProductScopeReviewError(
                "Analysis is not waiting for human review"
            )
        return await self._repository.save_human_review(
            analysis_id, expected_version, output
        )


class GetProductScopeAnalysisHandler:
    """按源文档 ID 查询当前唯一分析任务。"""

    def __init__(self, repository: ProductScopeAnalysisRepository) -> None:
        self._repository = repository

    async def execute(self, document_id: UUID) -> ProductScopeAnalysis:
        analysis = await self._repository.get_by_document_id(document_id)
        if analysis is None:
            raise ProductScopeAnalysisNotFoundError("Analysis does not exist")
        return analysis


class RetryProductScopeAnalysisHandler:
    """把外部依赖失败的分析重新放回持久化队列。"""

    def __init__(self, repository: ProductScopeAnalysisRepository) -> None:
        self._repository = repository

    async def execute(self, document_id: UUID) -> ProductScopeAnalysis:
        analysis = await self._repository.get_by_document_id(document_id)
        if analysis is None:
            raise ProductScopeAnalysisNotFoundError("Analysis does not exist")
        return await self._repository.retry_failed(analysis.id)
