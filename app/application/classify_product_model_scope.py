from __future__ import annotations

from typing import BinaryIO
from uuid import UUID

from app.application.classify_product_document_scope import (
    ProductDocumentNotFoundError,
    ProductScopeAnalysisNotFoundError,
)
from app.application.ports.document_parser import DocumentParser
from app.application.ports.ori_document_repository import OriDocumentRepository
from app.application.ports.product_model_scope_analysis_repository import (
    ProductModelScopeAnalysisRepository,
)
from app.application.ports.product_model_scope_analyzer import (
    ProductModelScopeAnalyzer,
)
from app.application.ports.product_model_scope_artifact_store import (
    ProductModelScopeArtifactStore,
)
from app.application.ports.product_scope_analysis_repository import (
    ProductScopeAnalysisRepository,
)
from app.business.product_parsing.model_scope_classifier import (
    ModelScopeDocumentTransformer,
)
from app.domain.document_ir import DocumentIR
from app.domain.ori_document import OriDocument
from app.domain.product_document_scope import ProductScopeAnalysis, ProductScopeDecision
from app.domain.product_model_scope import (
    ProductModelScopeAnalysis,
    ProductModelScopeAnalysisStatus,
)


class ProductModelScopeAnalysisNotFoundError(Exception):
    """请求的逐块型号范围任务不存在。"""


class ProductModelScopeResultNotReadyError(Exception):
    """逐块型号范围派生 JSON 尚未完成。"""


class GetProductModelScopeAnalysisHandler:
    """按父级产品范围分析 ID 查询可选的后续任务。"""

    def __init__(self, repository: ProductModelScopeAnalysisRepository) -> None:
        self._repository = repository

    async def execute_for_parent(
        self,
        product_scope_analysis_id: UUID,
    ) -> ProductModelScopeAnalysis | None:
        return await self._repository.get_by_product_scope_analysis_id(
            product_scope_analysis_id
        )


class RunProductModelScopeAnalysisHandler:
    """解析或复用 DocumentIR，生成派生 JSON 后完成独立后续任务。"""

    def __init__(
        self,
        document_repository: OriDocumentRepository,
        product_scope_repository: ProductScopeAnalysisRepository,
        model_scope_repository: ProductModelScopeAnalysisRepository,
        parser: DocumentParser,
        analyzer: ProductModelScopeAnalyzer,
        artifact_store: ProductModelScopeArtifactStore,
    ) -> None:
        self._document_repository = document_repository
        self._product_scope_repository = product_scope_repository
        self._model_scope_repository = model_scope_repository
        self._parser = parser
        self._analyzer = analyzer
        self._artifact_store = artifact_store

    async def execute(self, analysis_id: UUID) -> ProductModelScopeAnalysis:
        analysis = await self._model_scope_repository.get_by_id(analysis_id)
        if analysis is None:
            raise ProductModelScopeAnalysisNotFoundError(
                "Product model scope analysis does not exist"
            )
        parent = await self._product_scope_repository.get_by_id(
            analysis.product_scope_analysis_id
        )
        if parent is None:
            raise ProductScopeAnalysisNotFoundError("Parent analysis does not exist")
        if parent.final_decision is not ProductScopeDecision.MULTIPLE:
            raise ValueError("model scope analysis requires a MULTIPLE parent decision")
        document = await self._document_repository.get_by_id(parent.document_id)
        if document is None:
            raise ProductDocumentNotFoundError("Product document does not exist")

        document_ir = await self._load_or_parse_document_ir(parent, document)
        scoped_document = await ModelScopeDocumentTransformer(
            self._analyzer
        ).transform(document_ir, models=analysis.models)
        if analysis.attempt_count < 1:
            raise ValueError("claimed model scope analysis requires a positive attempt")
        result_object_key = await self._artifact_store.save_scoped_document(
            document_id=parent.document_id,
            attempt_number=analysis.attempt_count,
            document=scoped_document,
        )
        return await self._model_scope_repository.complete(
            analysis.id,
            result_object_key,
        )

    async def _load_or_parse_document_ir(
        self,
        parent: ProductScopeAnalysis,
        document: OriDocument,
    ) -> DocumentIR:
        # 父任务在文件名阶段直接判为 MULTIPLE 时尚无解析产物，由本任务补齐
        # 全文解析；其他路径复用已经持久化的不可变 DocumentIR。
        if parent.document_ir_object_key is not None:
            return await self._artifact_store.load_document_ir(
                parent.document_ir_object_key
            )
        artifacts = await self._parser.parse(document)
        await self._product_scope_repository.save_parse_artifacts(
            parent.id,
            artifacts,
        )
        await self._document_repository.update_page_count(
            document.id,
            artifacts.document_ir.page_count,
        )
        return artifacts.document_ir


class RetryProductModelScopeAnalysisHandler:
    """只把失败的逐块型号范围任务重新排队。"""

    def __init__(
        self,
        product_scope_repository: ProductScopeAnalysisRepository,
        model_scope_repository: ProductModelScopeAnalysisRepository,
    ) -> None:
        self._product_scope_repository = product_scope_repository
        self._model_scope_repository = model_scope_repository

    async def execute(self, document_id: UUID) -> ProductModelScopeAnalysis:
        parent = await self._product_scope_repository.get_by_document_id(document_id)
        if parent is None:
            raise ProductScopeAnalysisNotFoundError("Analysis does not exist")
        analysis = await self._model_scope_repository.get_by_product_scope_analysis_id(
            parent.id
        )
        if analysis is None:
            raise ProductModelScopeAnalysisNotFoundError(
                "Product model scope analysis does not exist"
            )
        return await self._model_scope_repository.retry_failed(analysis.id)


class DownloadProductModelScopeResultHandler:
    """仅在后续任务完成后打开派生 JSON 的受限临时流。"""

    def __init__(
        self,
        product_scope_repository: ProductScopeAnalysisRepository,
        model_scope_repository: ProductModelScopeAnalysisRepository,
        artifact_store: ProductModelScopeArtifactStore,
    ) -> None:
        self._product_scope_repository = product_scope_repository
        self._model_scope_repository = model_scope_repository
        self._artifact_store = artifact_store

    async def execute(self, document_id: UUID) -> BinaryIO:
        parent = await self._product_scope_repository.get_by_document_id(document_id)
        if parent is None:
            raise ProductScopeAnalysisNotFoundError("Analysis does not exist")
        analysis = await self._model_scope_repository.get_by_product_scope_analysis_id(
            parent.id
        )
        if analysis is None:
            raise ProductModelScopeAnalysisNotFoundError(
                "Product model scope analysis does not exist"
            )
        if (
            analysis.status is not ProductModelScopeAnalysisStatus.COMPLETED
            or analysis.result_object_key is None
        ):
            raise ProductModelScopeResultNotReadyError(
                "Product model scope result is not ready"
            )
        return await self._artifact_store.open_result(analysis.result_object_key)
