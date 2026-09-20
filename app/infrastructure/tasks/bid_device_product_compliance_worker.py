from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.evaluate_bid_device_product_compliance import (
    EvaluateProductComplianceHandler,
)
from app.domain.bid_device_product_compliance import ComplianceFailureStage
from app.infrastructure.db.repositories.bid_device_product_compliance_repository import (
    SqlAlchemyBidDeviceProductComplianceRepository,
)
from app.infrastructure.db.repositories.product_repository import (
    SqlAlchemyProductRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.aliyun_embedding_client import AliyunEmbeddingClient
from app.infrastructure.llm.deepseek_bid_device_product_compliance_agent import (
    DeepSeekBidDeviceProductComplianceAgent,
)
from app.infrastructure.mcp.mcp_units_converter import (
    McpUnitsConverter,
    UnitConversionContractError,
    UnitConversionServiceError,
)
from app.infrastructure.search.compliance_product_evidence_retriever import (
    ComplianceEvidenceEmbeddingError,
    ComplianceEvidenceRetrievalError,
    HybridComplianceProductEvidenceRetriever,
)
from app.infrastructure.search.elasticsearch_vector_index import ElasticsearchVectorIndex
from app.shared.config import Settings, get_settings
from app.shared.exceptions import BidDeviceProductComplianceConflictError


LOGGER = logging.getLogger(__name__)
PRODUCT_COMPLIANCE_WORKER_ID_PREFIX = "product-compliance-worker"


class SessionScopedComplianceRetriever:
    """每次检索使用独立会话，避免跨远程调用长期持有数据库事务。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        semantic_retriever: object,
        embedding_client: object,
        top_k: int,
        vector_min_similarity: float,
    ) -> None:
        self._session_factory = session_factory
        self._semantic_retriever = semantic_retriever
        self._embedding_client = embedding_client
        self._top_k = top_k
        self._vector_min_similarity = vector_min_similarity

    async def search(self, *, product_id, query):
        async with self._session_factory() as session:
            retriever = HybridComplianceProductEvidenceRetriever(
                product_repository=SqlAlchemyProductRepository(session),
                semantic_retriever=self._semantic_retriever,
                embedding_client=self._embedding_client,
                top_k=self._top_k,
                vector_min_similarity=self._vector_min_similarity,
            )
            return await retriever.search(product_id=product_id, query=query)


class BidDeviceProductComplianceWorker:
    """逐个领取产品任务并运行受控多步匹配 Agent。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        agent: object,
        retriever: object,
        unit_converter: object,
        max_steps: int,
        max_searches: int,
        poll_interval_seconds: float,
        lease_seconds: float,
        heartbeat_seconds: float,
        worker_id: str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if poll_interval_seconds < 0:
            raise ValueError("product compliance poll interval must not be negative")
        if lease_seconds <= 0 or not 0 < heartbeat_seconds < lease_seconds:
            raise ValueError("product compliance worker lease configuration is invalid")
        self._session_factory = session_factory
        self._agent = agent
        self._retriever = retriever
        self._unit_converter = unit_converter
        self._max_steps = max_steps
        self._max_searches = max_searches
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._worker_id = worker_id or f"{PRODUCT_COMPLIANCE_WORKER_ID_PREFIX}-{uuid4()}"
        self._now = now or (lambda: datetime.now(UTC))

    async def run_once(self) -> bool:
        async with self._session_factory() as session:
            repository = SqlAlchemyBidDeviceProductComplianceRepository(session)
            work_item = await repository.claim_next(
                self._worker_id,
                self._lease_deadline(),
            )
        if work_item is None:
            return False

        stop = asyncio.Event()
        heartbeat = asyncio.create_task(self._maintain_lease(work_item, stop))
        try:
            handler = EvaluateProductComplianceHandler(
                agent=self._agent,
                retriever=self._retriever,
                unit_converter=self._unit_converter,
                max_steps=self._max_steps,
                max_searches=self._max_searches,
            )
            evaluation = await handler.handle(work_item)
            async with self._session_factory() as session:
                await SqlAlchemyBidDeviceProductComplianceRepository(
                    session
                ).save_evaluation(work_item, self._worker_id, evaluation)
        except BidDeviceProductComplianceConflictError:
            # 租约丢失说明另一个 Worker 已接管，旧 Worker 不得覆盖或标记失败。
            raise
        except Exception as error:
            async with self._session_factory() as session:
                await SqlAlchemyBidDeviceProductComplianceRepository(session).mark_failed(
                    work_item,
                    self._worker_id,
                    stage=self._failure_stage(error),
                    error_code=type(error).__name__,
                )
            raise
        finally:
            stop.set()
            await heartbeat
        return True

    async def run_forever(self) -> None:
        while True:
            try:
                handled = await self.run_once()
            except Exception:
                # 不记录正文、Token 或远程响应，只记录异常栈与已持久化错误类型。
                LOGGER.exception("Product compliance worker operation failed")
                handled = False
            if not handled:
                await asyncio.sleep(self._poll_interval_seconds)

    async def _maintain_lease(self, work_item, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._heartbeat_seconds)
                return
            except TimeoutError:
                pass
            async with self._session_factory() as session:
                renewed = await SqlAlchemyBidDeviceProductComplianceRepository(
                    session
                ).renew_lease(
                    work_item.task_id,
                    self._worker_id,
                    work_item.generation,
                    self._lease_deadline(),
                )
            if not renewed:
                return

    def _lease_deadline(self) -> datetime:
        return self._now() + timedelta(seconds=self._lease_seconds)

    @staticmethod
    def _failure_stage(error: Exception) -> ComplianceFailureStage:
        if isinstance(error, (UnitConversionContractError, UnitConversionServiceError)):
            return ComplianceFailureStage.UNIT_CONVERSION
        if isinstance(error, ComplianceEvidenceEmbeddingError):
            return ComplianceFailureStage.EMBEDDING
        if isinstance(error, ComplianceEvidenceRetrievalError):
            return ComplianceFailureStage.RETRIEVAL
        return ComplianceFailureStage.AGENT


def build_bid_device_product_compliance_worker(
    settings: Settings,
) -> BidDeviceProductComplianceWorker:
    """使用现有 DeepSeek、Embedding、ES 和远程 mcp-units 配置组装 Worker。"""
    if settings.deepseek_api_key is None:
        raise RuntimeError("DeepSeek API key must be configured")
    if settings.embedding_base_url is None or settings.embedding_api_key is None:
        raise RuntimeError("Embedding endpoint and API key must be configured")
    if settings.mcp_units_url is None:
        raise RuntimeError("MCP_UNITS_URL must be configured")
    session_factory = get_session_factory()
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
    agent = DeepSeekBidDeviceProductComplianceAgent(
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.product_compliance_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )
    retriever = SessionScopedComplianceRetriever(
        session_factory=session_factory,
        semantic_retriever=vector_index,
        embedding_client=embedding,
        top_k=settings.product_compliance_retrieval_top_k,
        vector_min_similarity=settings.product_compliance_vector_min_similarity,
    )
    converter = McpUnitsConverter(
        endpoint_url=str(settings.mcp_units_url),
        bearer_token=settings.mcp_units_token,
        timeout_seconds=settings.mcp_units_timeout_seconds,
        max_retries=settings.mcp_units_max_retries,
        retry_backoff_seconds=settings.mcp_units_retry_backoff_seconds,
    )
    return BidDeviceProductComplianceWorker(
        session_factory=session_factory,
        agent=agent,
        retriever=retriever,
        unit_converter=converter,
        max_steps=settings.product_compliance_agent_max_steps,
        max_searches=settings.product_compliance_agent_max_searches,
        poll_interval_seconds=settings.product_compliance_worker_poll_interval_seconds,
        lease_seconds=settings.product_compliance_worker_lease_seconds,
        heartbeat_seconds=settings.product_compliance_worker_heartbeat_seconds,
    )


async def _run(*, once: bool) -> None:
    worker = build_bid_device_product_compliance_worker(get_settings())
    if once:
        await worker.run_once()
    else:
        await worker.run_forever()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Match classified bid devices against same-category products"
    )
    parser.add_argument("--once", action="store_true")
    arguments = parser.parse_args()
    asyncio.run(_run(once=arguments.once))


if __name__ == "__main__":
    main()
