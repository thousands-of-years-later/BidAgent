from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.classify_bid_device_category import (
    ClassifyBidDeviceCategoryHandler,
)
from app.domain.category_profile import CategorySemanticAspect
from app.domain.product_category_classification import (
    EXPECTED_CLASSIFICATION_CATEGORY_COUNT,
)
from app.infrastructure.db.repositories.bid_device_category_classification_repository import (
    SqlAlchemyBidDeviceCategoryClassificationRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.aliyun_embedding_client import AliyunEmbeddingClient
from app.infrastructure.llm.deepseek_bid_device_category_agent import (
    DeepSeekBidDeviceCategoryAgent,
)
from app.infrastructure.search.elasticsearch_vector_index import (
    ElasticsearchVectorIndex,
)
from app.shared.config import Settings, get_settings
from app.shared.exceptions import PersistenceError


LOGGER = logging.getLogger(__name__)
BID_DEVICE_CATEGORY_WORKER_ID_PREFIX = "bid-device-category-worker"


class BidDeviceCategoryClassificationWorker:
    """为已发布设备维护租约并执行名称、KNN、LLM 固定分类流程。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        category_retriever: object,
        embedding_client: object,
        semantic_mapper: object,
        disambiguator: object,
        weights,
        score_threshold,
        ambiguity_margin,
        poll_interval_seconds: float,
        lease_seconds: float,
        heartbeat_seconds: float,
        worker_id: str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if poll_interval_seconds < 0:
            raise ValueError("device category worker poll interval must not be negative")
        if lease_seconds <= 0 or not 0 < heartbeat_seconds < lease_seconds:
            raise ValueError("device category worker lease configuration is invalid")
        self._session_factory = session_factory
        self._category_retriever = category_retriever
        self._embedding_client = embedding_client
        self._semantic_mapper = semantic_mapper
        self._disambiguator = disambiguator
        self._handler_options = {
            "weights": weights,
            "score_threshold": score_threshold,
            "ambiguity_margin": ambiguity_margin,
            "expected_category_count": EXPECTED_CLASSIFICATION_CATEGORY_COUNT,
        }
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._worker_id = worker_id or (
            f"{BID_DEVICE_CATEGORY_WORKER_ID_PREFIX}-{uuid4()}"
        )
        self._now = now or (lambda: datetime.now(UTC))
        self._indices_ready = False

    async def run_once(self) -> bool:
        await self._ensure_indices()
        async with self._session_factory() as session:
            repository = SqlAlchemyBidDeviceCategoryClassificationRepository(session)
            work_item = await repository.claim_next(
                self._worker_id,
                self._lease_deadline(),
            )
        if work_item is None:
            return False

        stop = asyncio.Event()
        heartbeat = asyncio.create_task(self._maintain_lease(work_item, stop))
        try:
            async with self._session_factory() as session:
                repository = SqlAlchemyBidDeviceCategoryClassificationRepository(session)
                handler = ClassifyBidDeviceCategoryHandler(
                    repository=repository,
                    semantic_mapper=self._semantic_mapper,
                    embedding_client=self._embedding_client,
                    category_retriever=self._category_retriever,
                    disambiguator=self._disambiguator,
                    **self._handler_options,
                )
                await handler.handle(work_item, worker_id=self._worker_id)
        finally:
            stop.set()
            await heartbeat
        return True

    async def run_forever(self) -> None:
        while True:
            try:
                handled = await self.run_once()
            except PersistenceError:
                LOGGER.exception("Bid device category persistence operation failed")
                handled = False
            except Exception:
                # 具体远程失败已由应用层保存受限阶段和错误类型，日志不输出正文。
                LOGGER.exception("Bid device category worker operation failed")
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
                repository = SqlAlchemyBidDeviceCategoryClassificationRepository(session)
                renewed = await repository.renew_lease(
                    work_item.analysis.id,
                    self._worker_id,
                    work_item.analysis.generation,
                    self._lease_deadline(),
                )
            if not renewed:
                return

    def _lease_deadline(self) -> datetime:
        return self._now() + timedelta(seconds=self._lease_seconds)


def build_bid_device_category_classification_worker(
    settings: Settings,
) -> BidDeviceCategoryClassificationWorker:
    """复用现有 Embedding、Elasticsearch 与 DeepSeek 配置组装独立 Worker。"""
    if settings.embedding_base_url is None or settings.embedding_api_key is None:
        raise RuntimeError("Embedding endpoint and API key must be configured")
    if settings.deepseek_api_key is None:
        raise RuntimeError("DeepSeek API key must be configured")
    embedding = AliyunEmbeddingClient(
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
    agent = DeepSeekBidDeviceCategoryAgent(
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.bid_device_category_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )
    weights = {
        CategorySemanticAspect.功能: settings.bid_device_category_function_weight,
        CategorySemanticAspect.用途: settings.bid_device_category_purpose_weight,
        CategorySemanticAspect.适用场景: settings.bid_device_category_scenario_weight,
        CategorySemanticAspect.适用对象: settings.bid_device_category_audience_weight,
        CategorySemanticAspect.核心技术: settings.bid_device_category_technology_weight,
    }
    return BidDeviceCategoryClassificationWorker(
        session_factory=get_session_factory(),
        category_retriever=vector_index,
        embedding_client=embedding,
        semantic_mapper=agent,
        disambiguator=agent,
        weights=weights,
        score_threshold=settings.bid_device_category_score_threshold,
        ambiguity_margin=settings.bid_device_category_ambiguity_margin,
        poll_interval_seconds=settings.bid_device_category_worker_poll_interval_seconds,
        lease_seconds=settings.bid_device_category_worker_lease_seconds,
        heartbeat_seconds=settings.bid_device_category_worker_heartbeat_seconds,
    )


async def _run(*, once: bool) -> None:
    worker = build_bid_device_category_classification_worker(get_settings())
    if once:
        await worker.run_once()
    else:
        await worker.run_forever()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Classify extracted bid devices into company categories"
    )
    parser.add_argument("--once", action="store_true")
    arguments = parser.parse_args()
    asyncio.run(_run(once=arguments.once))


if __name__ == "__main__":
    main()

