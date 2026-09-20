from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.extract_bid_device_library import (
    BidDeviceLibraryExecutionError,
)
from app.application.extract_device_parameter_library import (
    RunDeviceParameterLibraryExtractionHandler,
)
from app.application.ports.bid_device_library_llm import BidDeviceLibraryLLM
from app.application.ports.bid_document_artifact_reader import (
    BidDocumentArtifactReader,
)
from app.application.ports.document_parser import DocumentParser
from app.domain.bid_document import BidDocumentType
from app.infrastructure.db.repositories.bid_device_library_repository import (
    SqlAlchemyBidDeviceLibraryRepository,
)
from app.infrastructure.db.repositories.bid_document_repository import (
    SqlAlchemyBidDocumentRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.deepseek_bid_device_library import (
    DeepSeekBidDeviceLibraryLLM,
)
from app.infrastructure.parsing.document_parser_router import (
    FormatRoutingDocumentParser,
)
from app.infrastructure.parsing.docx_document_parser import DocxDocumentParser
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_parser import MinerUDocumentParser
from app.infrastructure.storage.bid_document_artifact_reader import (
    MinioBidDocumentArtifactReader,
)
from app.infrastructure.storage.minio_factory import build_minio_object_storage
from app.shared.config import Settings, get_settings
from app.shared.constants import (
    DEFAULT_BID_DEVICE_FACT_BATCH_MAX_FIELDS,
    DEFAULT_BID_DEVICE_PROMPT_BATCH_CHARACTERS,
)
from app.shared.exceptions import PersistenceError


LOGGER = logging.getLogger(__name__)
DEVICE_PARAMETER_ARTIFACT_PREFIX = "bid-device-parameter"


class DeviceParameterLibraryWorker:
    """只领取设备参数文件，在解析与 LLM 期间维护排他租约。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        parser: DocumentParser,
        artifact_reader: BidDocumentArtifactReader,
        llm: BidDeviceLibraryLLM,
        poll_interval_seconds: float,
        lease_seconds: float,
        heartbeat_seconds: float,
        prompt_batch_characters: int = DEFAULT_BID_DEVICE_PROMPT_BATCH_CHARACTERS,
        fact_batch_max_fields: int = DEFAULT_BID_DEVICE_FACT_BATCH_MAX_FIELDS,
        worker_id: str | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if heartbeat_seconds >= lease_seconds:
            raise ValueError("heartbeat must be shorter than lease")
        if prompt_batch_characters <= 0:
            raise ValueError("prompt batch character limit must be positive")
        if fact_batch_max_fields <= 0:
            raise ValueError("fact batch field limit must be positive")
        self._session_factory = session_factory
        self._parser = parser
        self._artifact_reader = artifact_reader
        self._llm = llm
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._prompt_batch_characters = prompt_batch_characters
        self._fact_batch_max_fields = fact_batch_max_fields
        self._worker_id = worker_id or f"device-parameter-worker-{uuid4()}"
        self._now = now or (lambda: datetime.now(UTC))

    async def run_once(self) -> bool:
        async with self._session_factory() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session)
            extraction = await repository.claim_next(
                self._worker_id,
                self._lease_deadline(),
                BidDocumentType.DEVICE_PARAMETER_DOCUMENT,
            )
        if extraction is None:
            return False

        stop = asyncio.Event()
        heartbeat = asyncio.create_task(
            self._maintain_lease(extraction.id, extraction.generation, stop)
        )
        try:
            async with self._session_factory() as session:
                handler = RunDeviceParameterLibraryExtractionHandler(
                    document_repository=SqlAlchemyBidDocumentRepository(session),
                    library_repository=SqlAlchemyBidDeviceLibraryRepository(session),
                    parser=self._parser,
                    artifact_reader=self._artifact_reader,
                    llm=self._llm,
                    prompt_batch_characters=self._prompt_batch_characters,
                    fact_batch_max_fields=self._fact_batch_max_fields,
                )
                await handler.execute(
                    extraction.id,
                    worker_id=self._worker_id,
                    generation=extraction.generation,
                )
        except BidDeviceLibraryExecutionError as error:
            async with self._session_factory() as session:
                repository = SqlAlchemyBidDeviceLibraryRepository(session)
                await repository.mark_failed(
                    extraction.id,
                    self._worker_id,
                    extraction.generation,
                    error.stage,
                    error.error_code,
                )
            LOGGER.warning(
                "Device parameter library extraction failed",
                extra={
                    "extraction_id": str(extraction.id),
                    "failure_stage": error.stage.value,
                    "error_code": error.error_code,
                },
            )
        finally:
            stop.set()
            await heartbeat
        return True

    async def run_forever(self) -> None:
        while True:
            try:
                handled = await self.run_once()
            except PersistenceError:
                LOGGER.exception(
                    "Device parameter library worker persistence failure"
                )
                handled = False
            except Exception:
                # 未归类错误不写入正文或异常详情，交由租约过期重领。
                LOGGER.error(
                    "Device parameter library worker encountered an unexpected failure"
                )
                handled = False
            if not handled:
                await asyncio.sleep(self._poll_interval_seconds)

    async def _maintain_lease(
        self,
        extraction_id: UUID,
        generation: int,
        stop: asyncio.Event,
    ) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._heartbeat_seconds)
                return
            except TimeoutError:
                pass
            async with self._session_factory() as session:
                repository = SqlAlchemyBidDeviceLibraryRepository(session)
                renewed = await repository.renew_lease(
                    extraction_id,
                    self._worker_id,
                    generation,
                    self._lease_deadline(),
                )
            if not renewed:
                return

    def _lease_deadline(self) -> datetime:
        return self._now() + timedelta(seconds=self._lease_seconds)


def build_device_parameter_library_worker(
    settings: Settings,
) -> DeviceParameterLibraryWorker:
    missing_settings: list[str] = []
    if settings.deepseek_api_key is None:
        missing_settings.append("DEEPSEEK_API_KEY")
    if settings.mineru_api_token is None:
        missing_settings.append("MINERU_API_TOKEN")
    if missing_settings:
        raise RuntimeError(
            ", ".join(missing_settings)
            + " must be configured for device parameter worker"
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
            artifact_prefix=DEVICE_PARAMETER_ARTIFACT_PREFIX,
        ),
        docx_parser=DocxDocumentParser(
            storage=storage,
            artifact_prefix=DEVICE_PARAMETER_ARTIFACT_PREFIX,
        ),
    )
    return DeviceParameterLibraryWorker(
        session_factory=get_session_factory(),
        parser=parser,
        artifact_reader=MinioBidDocumentArtifactReader(
            storage=storage,
            spooled_memory_bytes=settings.bid_device_spooled_memory_bytes,
            max_artifact_bytes=settings.bid_device_max_artifact_bytes,
        ),
        llm=DeepSeekBidDeviceLibraryLLM(
            base_url=settings.deepseek_base_url,
            api_key=settings.deepseek_api_key,
            model=settings.deepseek_model,
            timeout_seconds=settings.deepseek_timeout_seconds,
            max_retries=settings.deepseek_max_retries,
            retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
            max_output_tokens=settings.bid_device_max_output_tokens,
            max_input_characters=settings.deepseek_max_input_characters,
        ),
        poll_interval_seconds=settings.bid_device_worker_poll_interval_seconds,
        lease_seconds=settings.bid_device_worker_lease_seconds,
        heartbeat_seconds=settings.bid_device_worker_heartbeat_seconds,
        prompt_batch_characters=settings.bid_device_prompt_batch_characters,
        fact_batch_max_fields=settings.bid_device_fact_batch_max_fields,
    )


def main() -> None:
    """命令行入口：python -m app.infrastructure.tasks.device_parameter_library_worker。"""

    asyncio.run(build_device_parameter_library_worker(get_settings()).run_forever())


if __name__ == "__main__":
    main()
