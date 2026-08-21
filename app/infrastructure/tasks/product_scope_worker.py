from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.classify_product_document_scope import (
    RunProductScopeAnalysisHandler,
)
from app.application.ports.document_parser import DocumentParser
from app.infrastructure.db.repositories.ori_document_repository import (
    SqlAlchemyOriDocumentRepository,
)
from app.infrastructure.db.repositories.product_scope_analysis_repository import (
    SqlAlchemyProductScopeAnalysisRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.deepseek_product_scope_analyzer import (
    DeepSeekProductScopeAnalyzer,
)
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.document_parser_router import FormatRoutingDocumentParser
from app.infrastructure.parsing.docx_document_parser import DocxDocumentParser
from app.infrastructure.parsing.mineru_document_parser import MinerUDocumentParser
from app.infrastructure.storage.minio_factory import build_minio_object_storage
from app.shared.config import Settings, get_settings
from app.shared.exceptions import ObjectStorageUnavailableError, PersistenceError


LOGGER = logging.getLogger(__name__)
KNOWN_ANALYSIS_FAILURES = (
    httpx.HTTPError,
    TimeoutError,
    ValueError,
    RuntimeError,
    ObjectStorageUnavailableError,
)


class ProductScopeWorker:
    """领取 PostgreSQL 任务并持续维护租约的单进程 Worker。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        parser: DocumentParser,
        analyzer: DeepSeekProductScopeAnalyzer,
        poll_interval_seconds: float,
        lease_seconds: float,
        heartbeat_seconds: float,
        worker_id: str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._parser = parser
        self._analyzer = analyzer
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._worker_id = worker_id or f"scope-worker-{uuid4()}"
        self._now = now or (lambda: datetime.now(UTC))

    async def run_once(self) -> bool:
        """执行至多一个任务；没有可领取任务时返回 False。"""
        async with self._session_factory() as session:
            claim_repository = SqlAlchemyProductScopeAnalysisRepository(session)
            analysis = await claim_repository.claim_next(
                self._worker_id,
                self._lease_deadline(),
            )
        if analysis is None:
            return False

        stop_heartbeat = asyncio.Event()
        heartbeat = asyncio.create_task(
            self._maintain_lease(analysis.id, stop_heartbeat)
        )
        try:
            async with self._session_factory() as session:
                repository = SqlAlchemyProductScopeAnalysisRepository(session)
                handler = RunProductScopeAnalysisHandler(
                    SqlAlchemyOriDocumentRepository(session),
                    repository,
                    self._parser,
                    self._analyzer,
                )
                await handler.execute(analysis.id)
        except KNOWN_ANALYSIS_FAILURES as error:
            # 仅保存异常类型，不保存可能包含原文或上游响应的异常消息。
            async with self._session_factory() as session:
                repository = SqlAlchemyProductScopeAnalysisRepository(session)
                await repository.mark_failed(analysis.id, type(error).__name__)
            LOGGER.warning(
                "Product scope analysis failed",
                extra={
                    "analysis_id": str(analysis.id),
                    "error_code": type(error).__name__,
                },
            )
        finally:
            stop_heartbeat.set()
            await heartbeat
        return True

    async def run_forever(self) -> None:
        """持续消费任务；数据库短暂失败时按固定配置间隔重试。"""
        while True:
            try:
                handled = await self.run_once()
            except PersistenceError:
                LOGGER.exception("Product scope worker persistence operation failed")
                handled = False
            if not handled:
                await asyncio.sleep(self._poll_interval_seconds)

    async def _maintain_lease(
        self,
        analysis_id: UUID,
        stop: asyncio.Event,
    ) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._heartbeat_seconds)
                return
            except TimeoutError:
                pass
            async with self._session_factory() as session:
                repository = SqlAlchemyProductScopeAnalysisRepository(session)
                renewed = await repository.renew_lease(
                    analysis_id,
                    self._worker_id,
                    self._lease_deadline(),
                )
            if not renewed:
                return

    def _lease_deadline(self) -> datetime:
        return self._now() + timedelta(seconds=self._lease_seconds)


def build_product_scope_worker(settings: Settings) -> ProductScopeWorker:
    """从环境配置组装 Worker，未提供密钥时在领取任务前失败。"""
    if settings.deepseek_api_key is None:
        raise RuntimeError("DEEPSEEK_API_KEY must be configured for the scope worker")
    if settings.mineru_api_token is None:
        raise RuntimeError("MINERU_API_TOKEN must be configured for the scope worker")
    storage = build_minio_object_storage(settings)
    mineru_client = MinerUApiClient(
        base_url=settings.mineru_base_url,
        api_token=settings.mineru_api_token,
        model_version=settings.mineru_model_version,
        language=settings.mineru_language,
        is_ocr=settings.mineru_is_ocr,
        enable_formula=settings.mineru_enable_formula,
        enable_table=settings.mineru_enable_table,
        connect_timeout_seconds=settings.mineru_connect_timeout_seconds,
        read_timeout_seconds=settings.mineru_read_timeout_seconds,
        upload_timeout_seconds=settings.mineru_upload_timeout_seconds,
        poll_interval_seconds=settings.mineru_poll_interval_seconds,
        task_timeout_seconds=settings.mineru_task_timeout_seconds,
        max_result_bytes=settings.mineru_max_result_bytes,
        max_retries=settings.mineru_max_retries,
        retry_backoff_seconds=settings.mineru_retry_backoff_seconds,
    )
    parser = FormatRoutingDocumentParser(
        pdf_parser=MinerUDocumentParser(storage=storage, client=mineru_client),
        docx_parser=DocxDocumentParser(storage=storage),
    )
    analyzer = DeepSeekProductScopeAnalyzer(
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.deepseek_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )
    return ProductScopeWorker(
        session_factory=get_session_factory(),
        parser=parser,
        analyzer=analyzer,
        poll_interval_seconds=settings.scope_worker_poll_interval_seconds,
        lease_seconds=settings.scope_worker_lease_seconds,
        heartbeat_seconds=settings.scope_worker_heartbeat_seconds,
    )


def main() -> None:
    """命令行入口：python -m app.infrastructure.tasks.product_scope_worker。"""
    asyncio.run(build_product_scope_worker(get_settings()).run_forever())


if __name__ == "__main__":
    main()
