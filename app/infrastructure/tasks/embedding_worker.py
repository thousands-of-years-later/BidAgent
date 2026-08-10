from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.sync_embeddings import (
    EmbeddingSyncOutcome,
    SyncCategoryEmbeddingHandler,
    SyncProductEmbeddingBatchHandler,
)
from app.domain.vector_index import CategoryEmbeddingWorkItem, ProductEmbeddingWorkItem
from app.infrastructure.db.repositories.category_profile_repository import (
    SqlAlchemyCategoryProfileRepository,
)
from app.infrastructure.db.repositories.product_repository import (
    SqlAlchemyProductRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.aliyun_embedding_client import AliyunEmbeddingClient
from app.infrastructure.search.elasticsearch_vector_index import (
    ElasticsearchVectorIndex,
)
from app.shared.config import Settings, get_settings
from app.shared.exceptions import PersistenceError, VectorIndexError


LOGGER = logging.getLogger(__name__)
WORKER_ID_PREFIX = "embedding-worker"


class EmbeddingWorker:
    """以短租约领取类别或 Product 语义块，并在外部调用期间维护所有权。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        embedding_client: object,
        vector_index: object,
        poll_interval_seconds: float,
        lease_seconds: float,
        heartbeat_seconds: float,
        batch_size: int,
        worker_id: str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if poll_interval_seconds < 0:
            raise ValueError("embedding worker poll interval must not be negative")
        if lease_seconds <= 0 or not 0 < heartbeat_seconds < lease_seconds:
            raise ValueError("embedding worker lease configuration is invalid")
        if batch_size <= 0:
            raise ValueError("embedding worker batch size must be positive")
        self._session_factory = session_factory
        self._embedding_client = embedding_client
        self._vector_index = vector_index
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._batch_size = batch_size
        self._worker_id = worker_id or f"{WORKER_ID_PREFIX}-{uuid4()}"
        self._now = now or (lambda: datetime.now(UTC))
        self._indices_ready = False
        self._prefer_category = True

    async def run_once(self) -> bool:
        """初始化索引并处理至多一个类别或一个 Product 批次。"""
        await self._ensure_indices()
        if self._prefer_category:
            category = await self._claim_category()
            if category is not None:
                self._prefer_category = False
                await self._process_category(category)
                return True
            products = await self._claim_products()
        else:
            products = await self._claim_products()
            if not products:
                category = await self._claim_category()
                if category is not None:
                    self._prefer_category = False
                    await self._process_category(category)
                    return True
        if products:
            self._prefer_category = True
            await self._process_products(products)
            return True
        return False

    async def run_forever(self) -> None:
        while True:
            try:
                handled = await self.run_once()
            except (PersistenceError, VectorIndexError):
                LOGGER.exception("Embedding worker infrastructure operation failed")
                handled = False
            if not handled:
                await asyncio.sleep(self._poll_interval_seconds)

    async def _ensure_indices(self) -> None:
        if not self._indices_ready:
            await self._vector_index.ensure_indices()
            self._indices_ready = True

    async def _claim_category(self) -> CategoryEmbeddingWorkItem | None:
        async with self._session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            return await repository.claim_next_embedding(
                self._worker_id,
                self._lease_deadline(),
            )

    async def _claim_products(self) -> tuple[ProductEmbeddingWorkItem, ...]:
        async with self._session_factory() as session:
            repository = SqlAlchemyProductRepository(session)
            return await repository.claim_embedding_batch(
                self._worker_id,
                self._lease_deadline(),
                limit=self._batch_size,
            )

    async def _process_category(self, work_item: CategoryEmbeddingWorkItem) -> None:
        stop = asyncio.Event()
        heartbeat = asyncio.create_task(
            self._maintain_category_lease(work_item, stop)
        )
        try:
            async with self._session_factory() as session:
                handler = SyncCategoryEmbeddingHandler(
                    SqlAlchemyCategoryProfileRepository(session),
                    self._embedding_client,
                    self._vector_index,
                )
                outcome = await handler.execute(work_item, self._worker_id)
                if outcome is EmbeddingSyncOutcome.RETRYABLE_FAILURE:
                    await asyncio.sleep(self._poll_interval_seconds)
        finally:
            stop.set()
            await heartbeat

    async def _process_products(
        self,
        work_items: tuple[ProductEmbeddingWorkItem, ...],
    ) -> None:
        stop = asyncio.Event()
        heartbeat = asyncio.create_task(
            self._maintain_product_leases(work_items, stop)
        )
        try:
            async with self._session_factory() as session:
                handler = SyncProductEmbeddingBatchHandler(
                    SqlAlchemyProductRepository(session),
                    self._embedding_client,
                    self._vector_index,
                )
                outcomes = await handler.execute(work_items, self._worker_id)
                if EmbeddingSyncOutcome.RETRYABLE_FAILURE in outcomes:
                    await asyncio.sleep(self._poll_interval_seconds)
        finally:
            stop.set()
            await heartbeat

    async def _maintain_category_lease(
        self,
        work_item: CategoryEmbeddingWorkItem,
        stop: asyncio.Event,
    ) -> None:
        category = work_item.category
        while not stop.is_set():
            if await self._wait_for_heartbeat(stop):
                return
            async with self._session_factory() as session:
                repository = SqlAlchemyCategoryProfileRepository(session)
                renewed = await repository.renew_embedding_lease(
                    category.id,
                    self._worker_id,
                    category.embedding_generation,
                    self._lease_deadline(),
                )
            if not renewed:
                return

    async def _maintain_product_leases(
        self,
        work_items: tuple[ProductEmbeddingWorkItem, ...],
        stop: asyncio.Event,
    ) -> None:
        semantic_ids = tuple(item.semantic_text.id for item in work_items)
        while not stop.is_set():
            if await self._wait_for_heartbeat(stop):
                return
            async with self._session_factory() as session:
                repository = SqlAlchemyProductRepository(session)
                renewed = await repository.renew_embedding_leases(
                    semantic_ids,
                    self._worker_id,
                    self._lease_deadline(),
                )
            if renewed != len(semantic_ids):
                return

    async def _wait_for_heartbeat(self, stop: asyncio.Event) -> bool:
        try:
            await asyncio.wait_for(stop.wait(), timeout=self._heartbeat_seconds)
            return True
        except TimeoutError:
            return False

    def _lease_deadline(self) -> datetime:
        return self._now() + timedelta(seconds=self._lease_seconds)


def build_embedding_worker(settings: Settings) -> EmbeddingWorker:
    """使用已配置的远程 Embedding、ES 和 PostgreSQL 组装独立 Worker。"""
    if settings.embedding_base_url is None or settings.embedding_api_key is None:
        raise RuntimeError("Embedding endpoint and API key must be configured")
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
    return EmbeddingWorker(
        session_factory=get_session_factory(),
        embedding_client=embedding_client,
        vector_index=vector_index,
        poll_interval_seconds=settings.embedding_worker_poll_interval_seconds,
        lease_seconds=settings.embedding_worker_lease_seconds,
        heartbeat_seconds=settings.embedding_worker_heartbeat_seconds,
        batch_size=settings.embedding_batch_size,
    )


async def _run(*, once: bool) -> None:
    worker = build_embedding_worker(get_settings())
    if once:
        await worker.run_once()
    else:
        await worker.run_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Synchronize embedding projections")
    parser.add_argument(
        "--once",
        action="store_true",
        help="process at most one category or Product batch",
    )
    arguments = parser.parse_args()
    asyncio.run(_run(once=arguments.once))


if __name__ == "__main__":
    main()
