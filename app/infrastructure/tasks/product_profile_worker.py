from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.generate_product_profile import (
    GenerateProductProfileHandler,
    SyncProductProfileEmbeddingHandler,
)
from app.domain.product_profile import ProductProfileStatus, ProductProfileWorkItem
from app.infrastructure.db.repositories.product_profile_repository import (
    SqlAlchemyProductProfileRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.aliyun_embedding_client import AliyunEmbeddingClient
from app.infrastructure.llm.deepseek_product_profile_extractor import (
    DeepSeekProductProfileExtractor,
)
from app.infrastructure.search.compatible_rerank_client import CompatibleRerankClient
from app.infrastructure.search.elasticsearch_vector_index import ElasticsearchVectorIndex
from app.shared.config import Settings, get_settings
from app.shared.constants import (
    DEFAULT_PRODUCT_PROFILE_RERANK_MIN_SCORE,
    DEFAULT_PRODUCT_PROFILE_VECTOR_MIN_SIMILARITY,
)
from app.shared.exceptions import (
    PersistenceError,
    ProductProfilePersistenceConflictError,
    VectorIndexError,
)


LOGGER = logging.getLogger(__name__)
PRODUCT_PROFILE_WORKER_ID_PREFIX = "product-profile-worker"


class ProductProfileWorker:
    """以短租约串联画像提取和六类画像向量同步两个可恢复阶段。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        embedding_client: object,
        vector_index: object,
        reranker: object,
        extractor: object,
        poll_interval_seconds: float,
        lease_seconds: float,
        heartbeat_seconds: float,
        vector_min_similarity: float = DEFAULT_PRODUCT_PROFILE_VECTOR_MIN_SIMILARITY,
        rerank_min_score: float = DEFAULT_PRODUCT_PROFILE_RERANK_MIN_SCORE,
        worker_id: str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if poll_interval_seconds < 0:
            raise ValueError("product profile worker poll interval must not be negative")
        if lease_seconds <= 0 or not 0 < heartbeat_seconds < lease_seconds:
            raise ValueError("product profile worker lease configuration is invalid")
        self._session_factory = session_factory
        self._embedding_client = embedding_client
        self._vector_index = vector_index
        self._reranker = reranker
        self._extractor = extractor
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._vector_min_similarity = vector_min_similarity
        self._rerank_min_score = rerank_min_score
        self._worker_id = worker_id or (
            f"{PRODUCT_PROFILE_WORKER_ID_PREFIX}-{uuid4()}"
        )
        self._now = now or (lambda: datetime.now(UTC))
        self._indices_ready = False

    async def run_once(self) -> bool:
        await self._ensure_indices()
        async with self._session_factory() as session:
            repository = SqlAlchemyProductProfileRepository(session)
            work_item = await repository.claim_next(
                self._worker_id,
                self._lease_deadline(),
            )
        if work_item is None:
            return False
        await self._process(work_item)
        return True

    async def run_forever(self) -> None:
        while True:
            try:
                handled = await self.run_once()
            except (
                PersistenceError,
                ProductProfilePersistenceConflictError,
                VectorIndexError,
                ValueError,
            ):
                LOGGER.exception("Product profile worker operation failed")
                handled = False
            if not handled:
                await asyncio.sleep(self._poll_interval_seconds)

    async def _ensure_indices(self) -> None:
        if not self._indices_ready:
            await self._vector_index.ensure_indices()
            self._indices_ready = True

    async def _process(self, work_item: ProductProfileWorkItem) -> None:
        stop = asyncio.Event()
        heartbeat = asyncio.create_task(self._maintain_lease(work_item, stop))
        try:
            async with self._session_factory() as session:
                repository = SqlAlchemyProductProfileRepository(session)
                if work_item.profile.status is ProductProfileStatus.DIRTY:
                    handler = GenerateProductProfileHandler(
                        repository=repository,
                        embedding_client=self._embedding_client,
                        retriever=self._vector_index,
                        reranker=self._reranker,
                        extractor=self._extractor,
                        vector_min_similarity=self._vector_min_similarity,
                        rerank_min_score=self._rerank_min_score,
                    )
                elif work_item.profile.status is ProductProfileStatus.VECTOR_DIRTY:
                    handler = SyncProductProfileEmbeddingHandler(
                        repository=repository,
                        embedding_client=self._embedding_client,
                        vector_index=self._vector_index,
                    )
                else:
                    raise ValueError("claimed product profile status is not workable")
                await handler.execute(work_item, self._worker_id)
        finally:
            stop.set()
            await heartbeat

    async def _maintain_lease(
        self,
        work_item: ProductProfileWorkItem,
        stop: asyncio.Event,
    ) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._heartbeat_seconds)
                return
            except TimeoutError:
                pass
            async with self._session_factory() as session:
                repository = SqlAlchemyProductProfileRepository(session)
                renewed = await repository.renew_lease(
                    work_item.profile.id,
                    self._worker_id,
                    work_item.profile.generation,
                    self._lease_deadline(),
                )
            if not renewed:
                return

    def _lease_deadline(self) -> datetime:
        return self._now() + timedelta(seconds=self._lease_seconds)


def build_product_profile_worker(settings: Settings) -> ProductProfileWorker:
    """由已显式配置的 Embedding、Rerank、DeepSeek、ES 和 PG 组装 Worker。"""
    if settings.embedding_base_url is None or settings.embedding_api_key is None:
        raise RuntimeError("Embedding endpoint and API key must be configured")
    if settings.deepseek_api_key is None:
        raise RuntimeError("DeepSeek API key must be configured")
    if (
        settings.rerank_base_url is None
        or settings.rerank_api_key is None
        or settings.rerank_model is None
    ):
        raise RuntimeError("Rerank endpoint, API key and model must be configured")
    embedding_client = AliyunEmbeddingClient(
        base_url=str(settings.embedding_base_url).rstrip("/"),
        api_key=settings.embedding_api_key,
        model=settings.embedding_model,
        dimension=settings.embedding_dimension,
        batch_size=settings.embedding_batch_size,
        timeout_seconds=settings.embedding_timeout_seconds,
        max_retries=settings.embedding_max_retries,
        retry_backoff_seconds=settings.embedding_retry_backoff_seconds,
    )
    vector_index = ElasticsearchVectorIndex(
        base_url=str(settings.elasticsearch_url).rstrip("/"),
        connect_timeout_seconds=settings.elasticsearch_connect_timeout_seconds,
        read_timeout_seconds=settings.elasticsearch_read_timeout_seconds,
        max_retries=settings.elasticsearch_max_retries,
        retry_backoff_seconds=settings.elasticsearch_retry_backoff_seconds,
    )
    reranker = CompatibleRerankClient(
        base_url=str(settings.rerank_base_url).rstrip("/"),
        api_key=settings.rerank_api_key,
        model=settings.rerank_model,
        timeout_seconds=settings.rerank_timeout_seconds,
        max_retries=settings.rerank_max_retries,
        retry_backoff_seconds=settings.rerank_retry_backoff_seconds,
    )
    extractor = DeepSeekProductProfileExtractor(
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.deepseek_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )
    return ProductProfileWorker(
        session_factory=get_session_factory(),
        embedding_client=embedding_client,
        vector_index=vector_index,
        reranker=reranker,
        extractor=extractor,
        poll_interval_seconds=settings.product_profile_worker_poll_interval_seconds,
        lease_seconds=settings.product_profile_worker_lease_seconds,
        heartbeat_seconds=settings.product_profile_worker_heartbeat_seconds,
        vector_min_similarity=settings.product_profile_vector_min_similarity,
        rerank_min_score=settings.product_profile_rerank_min_score,
    )


async def _run(*, once: bool) -> None:
    worker = build_product_profile_worker(get_settings())
    if once:
        await worker.run_once()
    else:
        await worker.run_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Product six-dimension profiles")
    parser.add_argument("--once", action="store_true")
    arguments = parser.parse_args()
    asyncio.run(_run(once=arguments.once))


if __name__ == "__main__":
    main()
