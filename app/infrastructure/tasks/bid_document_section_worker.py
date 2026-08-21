from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.classify_bid_document_section import (
    BidDocumentSectionExecutionError,
    RunBidDocumentSectionAnalysisHandler,
)
from app.application.ports.bid_document_section_selector import (
    BidDocumentSectionSelector,
)
from app.application.ports.document_parser import DocumentParser
from app.application.ports.docx_tender_directory_fallback import (
    DocxTenderDirectoryFallback,
)
from app.infrastructure.db.repositories.bid_document_repository import (
    SqlAlchemyBidDocumentRepository,
)
from app.infrastructure.db.repositories.bid_document_section_repository import (
    SqlAlchemyBidDocumentSectionAnalysisRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.deepseek_bid_document_section_selector import (
    DeepSeekBidDocumentSectionSelector,
)
from app.infrastructure.parsing.document_parser_router import (
    FormatRoutingDocumentParser,
)
from app.infrastructure.parsing.docx_document_parser import DocxDocumentParser
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_parser import MinerUDocumentParser
from app.infrastructure.parsing.local_docx_tender_directory_fallback import (
    LocalDocxTenderDirectoryFallback,
)
from app.infrastructure.storage.minio_factory import build_minio_object_storage
from app.shared.config import Settings, get_settings
from app.shared.exceptions import PersistenceError


LOGGER = logging.getLogger(__name__)
BID_SECTION_ARTIFACT_PREFIX = "bid-section"


class BidDocumentSectionWorker:
    """领取招标章节任务，并在 MinerU/LLM 调用期间维护租约。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        parser: DocumentParser,
        selector: BidDocumentSectionSelector,
        docx_directory_fallback: DocxTenderDirectoryFallback | None = None,
        poll_interval_seconds: float,
        lease_seconds: float,
        heartbeat_seconds: float,
        worker_id: str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._parser = parser
        self._selector = selector
        self._docx_directory_fallback = docx_directory_fallback
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._worker_id = worker_id or f"bid-section-worker-{uuid4()}"
        self._now = now or (lambda: datetime.now(UTC))

    async def run_once(self) -> bool:
        async with self._session_factory() as session:
            repository = SqlAlchemyBidDocumentSectionAnalysisRepository(session)
            analysis = await repository.claim_next(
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
                handler = RunBidDocumentSectionAnalysisHandler(
                    SqlAlchemyBidDocumentRepository(session),
                    SqlAlchemyBidDocumentSectionAnalysisRepository(session),
                    self._parser,
                    self._selector,
                    docx_directory_fallback=self._docx_directory_fallback,
                )
                await handler.execute(analysis.id)
        except BidDocumentSectionExecutionError as error:
            async with self._session_factory() as session:
                repository = SqlAlchemyBidDocumentSectionAnalysisRepository(session)
                await repository.mark_failed(
                    analysis.id,
                    error.stage,
                    error.error_code,
                )
            LOGGER.warning(
                "Bid document section analysis failed",
                extra={
                    "analysis_id": str(analysis.id),
                    "failure_stage": error.stage.value,
                    "error_code": error.error_code,
                },
            )
        finally:
            stop_heartbeat.set()
            await heartbeat
        return True

    async def run_forever(self) -> None:
        while True:
            try:
                handled = await self.run_once()
            except PersistenceError:
                LOGGER.exception("Bid document section worker persistence failure")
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
                repository = SqlAlchemyBidDocumentSectionAnalysisRepository(session)
                renewed = await repository.renew_lease(
                    analysis_id,
                    self._worker_id,
                    self._lease_deadline(),
                )
            if not renewed:
                return

    def _lease_deadline(self) -> datetime:
        return self._now() + timedelta(seconds=self._lease_seconds)


def build_bid_document_section_worker(settings: Settings) -> BidDocumentSectionWorker:
    """使用官方 MinerU、DOCX 和 DeepSeek 配置组装独立 Worker。"""
    if settings.deepseek_api_key is None:
        raise RuntimeError(
            "DEEPSEEK_API_KEY must be configured for the bid section worker"
        )
    if settings.mineru_api_token is None:
        raise RuntimeError(
            "MINERU_API_TOKEN must be configured for the bid section worker"
        )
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
        pdf_parser=MinerUDocumentParser(
            storage=storage,
            client=mineru_client,
            artifact_prefix=BID_SECTION_ARTIFACT_PREFIX,
        ),
        docx_parser=DocxDocumentParser(
            storage=storage,
            artifact_prefix=BID_SECTION_ARTIFACT_PREFIX,
        ),
    )
    selector = DeepSeekBidDocumentSectionSelector(
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.deepseek_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )
    return BidDocumentSectionWorker(
        session_factory=get_session_factory(),
        parser=parser,
        selector=selector,
        docx_directory_fallback=LocalDocxTenderDirectoryFallback(
            storage=storage,
        ),
        poll_interval_seconds=settings.bid_section_worker_poll_interval_seconds,
        lease_seconds=settings.bid_section_worker_lease_seconds,
        heartbeat_seconds=settings.bid_section_worker_heartbeat_seconds,
    )


def main() -> None:
    """命令行入口：python -m app.infrastructure.tasks.bid_document_section_worker。"""
    asyncio.run(build_bid_document_section_worker(get_settings()).run_forever())


if __name__ == "__main__":
    main()
