from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.classify_product_category import ClassifyProductCategoryHandler
from app.domain.product_profile import ProductProfileAspect
from app.infrastructure.db.repositories.product_category_classification_repository import (
    SqlAlchemyProductCategoryClassificationRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.aliyun_embedding_client import AliyunEmbeddingClient
from app.infrastructure.llm.deepseek_product_category_disambiguator import (
    DeepSeekProductCategoryDisambiguator,
)
from app.infrastructure.search.compatible_rerank_client import CompatibleRerankClient
from app.infrastructure.search.elasticsearch_vector_index import ElasticsearchVectorIndex
from app.shared.config import Settings, get_settings


LOGGER = logging.getLogger(__name__)
PRODUCT_CATEGORY_WORKER_ID_PREFIX = "product-category-worker"


class ProductCategoryClassificationWorker:
    """用数据库租约领取已就绪 Product，远程处理后以双指纹条件写回。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        category_retriever: object,
        semantic_retriever: object,
        embedding_client: object,
        reranker: object,
        disambiguator: object,
        weights,
        score_threshold,
        ambiguity_margin,
        retrieval_top_k: int,
        rerank_top_n: int,
        vector_min_similarity: float,
        rerank_min_score: float,
        poll_interval_seconds: float,
        lease_seconds: float,
        heartbeat_seconds: float,
        worker_id: str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if poll_interval_seconds < 0:
            raise ValueError("product category worker poll interval must not be negative")
        if lease_seconds <= 0 or not 0 < heartbeat_seconds < lease_seconds:
            raise ValueError("product category worker lease configuration is invalid")
        self._session_factory = session_factory
        self._category_retriever = category_retriever
        self._semantic_retriever = semantic_retriever
        self._embedding_client = embedding_client
        self._reranker = reranker
        self._disambiguator = disambiguator
        self._handler_options = {
            "weights": weights,
            "score_threshold": score_threshold,
            "ambiguity_margin": ambiguity_margin,
            "retrieval_top_k": retrieval_top_k,
            "rerank_top_n": rerank_top_n,
            "vector_min_similarity": vector_min_similarity,
            "rerank_min_score": rerank_min_score,
        }
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._worker_id = worker_id or f"{PRODUCT_CATEGORY_WORKER_ID_PREFIX}-{uuid4()}"
        self._now = now or (lambda: datetime.now(UTC))
        self._indices_ready = False

    async def run_once(self) -> bool:
        await self._ensure_indices()
        async with self._session_factory() as session:
            repository = SqlAlchemyProductCategoryClassificationRepository(session)
            work_item = await repository.claim_next(self._worker_id, self._lease_deadline())
        if work_item is None:
            return await self._sync_one_projection()
        stop = asyncio.Event()
        heartbeat = asyncio.create_task(self._maintain_lease(work_item, stop))
        try:
            async with self._session_factory() as session:
                repository = SqlAlchemyProductCategoryClassificationRepository(session)
                handler = ClassifyProductCategoryHandler(
                    repository=repository,
                    category_retriever=self._category_retriever,
                    semantic_retriever=self._semantic_retriever,
                    embedding_client=self._embedding_client,
                    reranker=self._reranker,
                    disambiguator=self._disambiguator,
                    **self._handler_options,
                )
                await handler.handle(work_item, worker_id=self._worker_id)
        finally:
            stop.set()
            await heartbeat
        return True

    async def _sync_one_projection(self) -> bool:
        """分类空闲时同步一个 ES 投影；失败保留 NOT_DONE，下一轮安全重试。"""
        async with self._session_factory() as session:
            repository = SqlAlchemyProductCategoryClassificationRepository(session)
            projection = await repository.claim_pending_projection()
        if projection is None:
            return False
        await self._category_retriever.sync_product_category_projection(
            product_id=projection.product_id,
            category_id=projection.category_id,
            semantic_texts=projection.semantic_texts,
            profile_embeddings=projection.product_profile_embeddings,
        )
        async with self._session_factory() as session:
            repository = SqlAlchemyProductCategoryClassificationRepository(session)
            await repository.complete_projection(projection)
        return True

    async def run_forever(self) -> None:
        while True:
            try:
                handled = await self.run_once()
            except Exception:
                LOGGER.exception("Product category classification worker operation failed")
                handled = False
            if not handled:
                await asyncio.sleep(self._poll_interval_seconds)

    async def _ensure_indices(self) -> None:
        if not self._indices_ready:
            await self._category_retriever.ensure_indices()
            self._indices_ready = True

    async def _maintain_lease(self, work_item, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._heartbeat_seconds)
                return
            except TimeoutError:
                pass
            async with self._session_factory() as session:
                repository = SqlAlchemyProductCategoryClassificationRepository(session)
                renewed = await repository.renew_lease(
                    work_item.analysis.id,
                    self._worker_id,
                    work_item.analysis.version,
                    self._lease_deadline(),
                )
            if not renewed:
                return

    def _lease_deadline(self) -> datetime:
        return self._now() + timedelta(seconds=self._lease_seconds)


def build_product_category_classification_worker(settings: Settings) -> ProductCategoryClassificationWorker:
    """只在所有远程依赖均显式配置时组装分类 Worker。"""
    if settings.embedding_base_url is None or settings.embedding_api_key is None:
        raise RuntimeError("Embedding endpoint and API key must be configured")
    if settings.deepseek_api_key is None:
        raise RuntimeError("DeepSeek API key must be configured")
    if settings.rerank_base_url is None or settings.rerank_api_key is None or settings.rerank_model is None:
        raise RuntimeError("Rerank endpoint, API key and model must be configured")
    embedding = AliyunEmbeddingClient(
        base_url=str(settings.embedding_base_url).rstrip("/"), api_key=settings.embedding_api_key,
        model=settings.embedding_model, dimension=settings.embedding_dimension,
        batch_size=settings.embedding_batch_size, timeout_seconds=settings.embedding_timeout_seconds,
        max_retries=settings.embedding_max_retries, retry_backoff_seconds=settings.embedding_retry_backoff_seconds,
    )
    vector_index = ElasticsearchVectorIndex(
        base_url=str(settings.elasticsearch_url).rstrip("/"),
        connect_timeout_seconds=settings.elasticsearch_connect_timeout_seconds,
        read_timeout_seconds=settings.elasticsearch_read_timeout_seconds,
        max_retries=settings.elasticsearch_max_retries,
        retry_backoff_seconds=settings.elasticsearch_retry_backoff_seconds,
    )
    reranker = CompatibleRerankClient(
        base_url=str(settings.rerank_base_url).rstrip("/"), api_key=settings.rerank_api_key,
        model=settings.rerank_model, timeout_seconds=settings.rerank_timeout_seconds,
        max_retries=settings.rerank_max_retries, retry_backoff_seconds=settings.rerank_retry_backoff_seconds,
    )
    disambiguator = DeepSeekProductCategoryDisambiguator(
        base_url=settings.deepseek_base_url, api_key=settings.deepseek_api_key,
        model=settings.deepseek_model, timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.deepseek_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )
    weights = {
        ProductProfileAspect.功能: settings.product_category_function_weight,
        ProductProfileAspect.用途: settings.product_category_purpose_weight,
        ProductProfileAspect.适用场景: settings.product_category_scenario_weight,
        ProductProfileAspect.适用对象: settings.product_category_audience_weight,
        ProductProfileAspect.核心技术: settings.product_category_technology_weight,
    }
    return ProductCategoryClassificationWorker(
        session_factory=get_session_factory(), category_retriever=vector_index,
        semantic_retriever=vector_index, embedding_client=embedding, reranker=reranker,
        disambiguator=disambiguator, weights=weights,
        score_threshold=settings.product_category_score_threshold,
        ambiguity_margin=settings.product_category_ambiguity_margin,
        retrieval_top_k=settings.product_category_rag_retrieval_top_k,
        rerank_top_n=settings.product_category_rag_rerank_top_n,
        vector_min_similarity=settings.product_category_rag_vector_min_similarity,
        rerank_min_score=settings.product_category_rag_rerank_min_score,
        poll_interval_seconds=settings.product_category_worker_poll_interval_seconds,
        lease_seconds=settings.product_category_worker_lease_seconds,
        heartbeat_seconds=settings.product_category_worker_heartbeat_seconds,
    )


async def _run(*, once: bool) -> None:
    worker = build_product_category_classification_worker(get_settings())
    if once:
        await worker.run_once()
    else:
        await worker.run_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Classify Product into one of seven categories")
    parser.add_argument("--once", action="store_true")
    arguments = parser.parse_args()
    asyncio.run(_run(once=arguments.once))


if __name__ == "__main__":
    main()
