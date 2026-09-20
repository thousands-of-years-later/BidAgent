from __future__ import annotations

from uuid import UUID

from app.application.ports.embedding_client import EmbeddingClient
from app.application.ports.product_repository import ProductRepository
from app.application.ports.product_semantic_retriever import ProductSemanticRetriever
from app.domain.bid_device_product_compliance import ProductEvidenceSnippet


DEFAULT_COMPLIANCE_RETRIEVAL_TOP_K = 8
DEFAULT_COMPLIANCE_VECTOR_MIN_SIMILARITY = 0.2


class ComplianceEvidenceEmbeddingError(RuntimeError):
    """查询向量生成失败，保留独立技术阶段。"""


class ComplianceEvidenceRetrievalError(RuntimeError):
    """产品语义快照读取或 Elasticsearch 混合召回失败。"""


class HybridComplianceProductEvidenceRetriever:
    """在单个产品内复用当前 PG 快照约束的 BM25+kNN 混合召回。"""

    def __init__(
        self,
        *,
        product_repository: ProductRepository,
        semantic_retriever: ProductSemanticRetriever,
        embedding_client: EmbeddingClient,
        top_k: int = DEFAULT_COMPLIANCE_RETRIEVAL_TOP_K,
        vector_min_similarity: float = DEFAULT_COMPLIANCE_VECTOR_MIN_SIMILARITY,
    ) -> None:
        if top_k <= 0 or not -1 <= vector_min_similarity <= 1:
            raise ValueError("compliance retrieval configuration is invalid")
        self._product_repository = product_repository
        self._semantic_retriever = semantic_retriever
        self._embedding_client = embedding_client
        self._top_k = top_k
        self._vector_min_similarity = vector_min_similarity

    async def search(
        self,
        *,
        product_id: UUID,
        query: str,
    ) -> tuple[ProductEvidenceSnippet, ...]:
        normalized_query = query.strip()
        if not normalized_query:
            raise ValueError("compliance retrieval query must not be blank")
        try:
            semantic_texts = await self._product_repository.get_semantic_texts(product_id)
        except Exception as error:
            raise ComplianceEvidenceRetrievalError(
                "current product semantic snapshot could not be loaded"
            ) from error
        if not semantic_texts:
            return ()
        try:
            vectors = await self._embedding_client.embed_texts((normalized_query,))
        except Exception as error:
            raise ComplianceEvidenceEmbeddingError(
                "compliance retrieval query could not be embedded"
            ) from error
        if len(vectors) != 1:
            raise ValueError("compliance query embedding response count is invalid")
        try:
            candidates = await self._semantic_retriever.hybrid_retrieve(
                product_id=product_id,
                expected_documents=semantic_texts,
                bm25_query=normalized_query,
                vector_query=normalized_query,
                query_vector=vectors[0],
                top_k=self._top_k,
                vector_min_similarity=self._vector_min_similarity,
            )
        except Exception as error:
            raise ComplianceEvidenceRetrievalError(
                "product hybrid retrieval failed"
            ) from error
        current_by_document_id = {
            item.es_document_id: item for item in semantic_texts
        }
        evidence: list[ProductEvidenceSnippet] = []
        for candidate in candidates:
            current = current_by_document_id.get(candidate.document_id)
            # ES 适配器本身也校验 hash/generation；这里再次限定来源映射，防止
            # 非当前产品文档 ID 被 Agent 引用。
            if (
                current is None
                or current.source_hash != candidate.source_hash
                or current.embedding_generation != candidate.generation
            ):
                continue
            evidence.append(
                ProductEvidenceSnippet(
                    source_id=current.id,
                    text=current.semantic_text,
                    source_pointer=current.source_refs[0].source_pointer,
                )
            )
        return tuple(evidence)
