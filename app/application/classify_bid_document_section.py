from __future__ import annotations

from uuid import UUID

from app.agents.bid_document_section_output_schemas import UNKNOWN_SECTION_IDENTIFIER
from app.agents.bid_document_section_prompts import BID_DOCUMENT_SECTION_PROMPT_VERSION
from app.application.ports.bid_document_repository import BidDocumentRepository
from app.application.ports.bid_document_section_analysis_repository import (
    BidDocumentSectionAnalysisRepository,
)
from app.application.ports.bid_document_section_selector import (
    BidDocumentSectionSelector,
)
from app.application.ports.document_parser import DocumentParser
from app.application.ports.docx_tender_directory_fallback import (
    DocxTenderDirectoryFallback,
)
from app.business.bid_parsing.tender_section_catalog import (
    TenderSectionCatalogExtractor,
)
from app.domain.bid_document import BidDocumentType
from app.domain.bid_document_section import (
    BidDocumentSectionAnalysis,
    BidDocumentSectionAnalysisStatus,
    BidDocumentSectionFailureStage,
)
from app.domain.ori_document import DocumentFormat
from app.infrastructure.llm.deepseek_bid_document_section_selector import (
    TenderSectionPromptTooLargeError,
)


class BidDocumentNotFoundError(Exception):
    """请求的投标输入文档不存在。"""


class BidDocumentSectionAnalysisNotFoundError(Exception):
    """请求的章节分析不存在。"""


class BidDocumentSectionAnalysisConflictError(Exception):
    """章节分析当前状态不允许请求的状态转换。"""


class BidDocumentSectionExecutionError(Exception):
    """携带受限阶段和异常类型的后台任务技术失败。"""

    def __init__(
        self,
        stage: BidDocumentSectionFailureStage,
        error_code: str,
    ) -> None:
        self.stage = stage
        self.error_code = error_code
        super().__init__(f"bid section analysis failed at {stage.value}: {error_code}")


class RunBidDocumentSectionAnalysisHandler:
    """解析招标文件目录并严格选择设备参数章节。"""

    def __init__(
        self,
        document_repository: BidDocumentRepository,
        analysis_repository: BidDocumentSectionAnalysisRepository,
        parser: DocumentParser,
        selector: BidDocumentSectionSelector,
        docx_directory_fallback: DocxTenderDirectoryFallback | None = None,
        catalog_extractor: TenderSectionCatalogExtractor | None = None,
    ) -> None:
        self._document_repository = document_repository
        self._analysis_repository = analysis_repository
        self._parser = parser
        self._selector = selector
        self._docx_directory_fallback = docx_directory_fallback
        self._catalog_extractor = catalog_extractor or TenderSectionCatalogExtractor()

    async def execute(self, analysis_id: UUID) -> BidDocumentSectionAnalysis:
        analysis = await self._analysis_repository.get_by_id(analysis_id)
        if analysis is None:
            raise BidDocumentSectionAnalysisNotFoundError(
                "Bid document section analysis does not exist"
            )
        document = await self._document_repository.get_by_id(analysis.document_id)
        if document is None:
            raise BidDocumentNotFoundError("Bid document does not exist")
        if document.document_type is not BidDocumentType.TENDER_DOCUMENT:
            raise ValueError("section analysis requires a TENDER_DOCUMENT")

        await self._analysis_repository.set_status(
            analysis_id,
            BidDocumentSectionAnalysisStatus.PARSING,
        )
        try:
            artifacts = await self._parser.parse(document)
        except Exception as error:
            raise self._execution_error(
                BidDocumentSectionFailureStage.PARSER,
                error,
            ) from error
        await self._analysis_repository.save_parse_artifacts(analysis_id, artifacts)
        await self._document_repository.update_page_count(
            document.id,
            artifacts.document_ir.page_count,
        )

        try:
            candidates = self._catalog_extractor.extract(artifacts.document_ir)
        except Exception as error:
            raise self._execution_error(
                BidDocumentSectionFailureStage.DIRECTORY,
                error,
            ) from error
        if (
            not candidates
            and document.file_format is DocumentFormat.DOCX
            and self._docx_directory_fallback is not None
        ):
            try:
                candidates = await self._docx_directory_fallback.extract(document)
            except Exception as error:
                raise self._execution_error(
                    BidDocumentSectionFailureStage.DIRECTORY,
                    error,
                ) from error
        if not candidates:
            # 只有真实目录及 DOCX 专用目录规则均为空时才读取 TITLE。
            # TITLE 不是实际目录，不按格式或目录层级区分；提取器只把包含
            # “第 x 章/部分/节”的 TITLE 复用候选结构发送给 LLM。
            try:
                candidates = self._catalog_extractor.extract_body_titles(
                    artifacts.document_ir
                )
            except Exception as error:
                raise self._execution_error(
                    BidDocumentSectionFailureStage.DIRECTORY,
                    error,
                ) from error
        await self._analysis_repository.save_candidates(analysis_id, candidates)
        if not candidates:
            return await self._analysis_repository.require_human_review(analysis_id)

        await self._analysis_repository.set_status(
            analysis_id,
            BidDocumentSectionAnalysisStatus.SELECTING,
        )
        try:
            output = await self._selector.select_section(candidates)
        except TenderSectionPromptTooLargeError:
            return await self._analysis_repository.require_human_review(analysis_id)
        except Exception as error:
            raise self._execution_error(
                BidDocumentSectionFailureStage.LLM,
                error,
            ) from error
        if output.section_identifier == UNKNOWN_SECTION_IDENTIFIER:
            return await self._analysis_repository.require_human_review(analysis_id)
        return await self._analysis_repository.complete(
            analysis_id,
            output.section_identifier,
            model_name=self._selector.model_name,
            prompt_version=BID_DOCUMENT_SECTION_PROMPT_VERSION,
        )

    @staticmethod
    def _execution_error(
        stage: BidDocumentSectionFailureStage,
        error: Exception,
    ) -> BidDocumentSectionExecutionError:
        return BidDocumentSectionExecutionError(stage, type(error).__name__)


class GetBidDocumentSectionAnalysisHandler:
    """按招标文件 ID 查询唯一章节分析。"""

    def __init__(self, repository: BidDocumentSectionAnalysisRepository) -> None:
        self._repository = repository

    async def execute(self, document_id: UUID) -> BidDocumentSectionAnalysis:
        analysis = await self._repository.get_by_document_id(document_id)
        if analysis is None:
            raise BidDocumentSectionAnalysisNotFoundError(
                "Bid document section analysis does not exist"
            )
        return analysis


class RetryBidDocumentSectionAnalysisHandler:
    """仅重新排队技术失败的章节分析。"""

    def __init__(self, repository: BidDocumentSectionAnalysisRepository) -> None:
        self._repository = repository

    async def execute(self, document_id: UUID) -> BidDocumentSectionAnalysis:
        analysis = await self._repository.get_by_document_id(document_id)
        if analysis is None:
            raise BidDocumentSectionAnalysisNotFoundError(
                "Bid document section analysis does not exist"
            )
        if analysis.status is not BidDocumentSectionAnalysisStatus.FAILED:
            raise BidDocumentSectionAnalysisConflictError(
                "Only FAILED bid document section analyses can be retried"
            )
        return await self._repository.retry_failed(analysis.id)
