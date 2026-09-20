from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.extract_bid_device_library import (
    BidDeviceLibraryExecutionError,
    RunBidDeviceLibraryExtractionHandler,
)
from app.application.ports.bid_device_library_llm import BidDeviceLibraryLLM
from app.application.ports.bid_table_vision import (
    BidTableVision,
    TenderTableVisualImagePreparer,
)
from app.application.ports.bid_document_artifact_reader import BidDocumentArtifactReader
from app.application.ports.tender_typography import TenderTypographyExtractor
from app.infrastructure.db.repositories.bid_device_library_repository import (
    SqlAlchemyBidDeviceLibraryRepository,
)
from app.infrastructure.db.repositories.bid_document_repository import (
    SqlAlchemyBidDocumentRepository,
)
from app.infrastructure.db.repositories.bid_document_section_repository import (
    SqlAlchemyBidDocumentSectionAnalysisRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.deepseek_bid_device_library import (
    DeepSeekBidDeviceLibraryLLM,
)
from app.infrastructure.llm.openai_bid_table_vision import (
    OpenAICompatibleBidTableVision,
)
from app.infrastructure.parsing.pdfium_table_renderer import (
    PdfiumIsolatedTableRenderer,
    PdfiumTenderTableRenderer,
)
from app.infrastructure.parsing.bid_table_visual_preparer import (
    BidTableVisualImagePreparer,
)
from app.infrastructure.parsing.docx_to_pdf_converter import (
    LibreOfficeDocxToPdfConverter,
)
from app.infrastructure.parsing.tender_typography import (
    FormatRoutingTenderTypographyExtractor,
)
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
from app.domain.bid_document import BidDocumentType


LOGGER = logging.getLogger(__name__)


class BidDeviceLibraryWorker:
    """在长耗时文档/LLM 操作期间以 owner 和 generation 维护排他租约。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        artifact_reader: BidDocumentArtifactReader,
        typography_extractor: TenderTypographyExtractor,
        llm: BidDeviceLibraryLLM,
        vision: BidTableVision,
        visual_image_preparer: TenderTableVisualImagePreparer | None = None,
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
        self._artifact_reader = artifact_reader
        self._typography_extractor = typography_extractor
        self._llm = llm
        self._vision = vision
        self._visual_image_preparer = visual_image_preparer
        self._poll_interval_seconds = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._prompt_batch_characters = prompt_batch_characters
        self._fact_batch_max_fields = fact_batch_max_fields
        self._worker_id = worker_id or f"bid-device-worker-{uuid4()}"
        self._now = now or (lambda: datetime.now(UTC))

    async def run_once(self) -> bool:
        async with self._session_factory() as session:
            repository = SqlAlchemyBidDeviceLibraryRepository(session)
            extraction = await repository.claim_next(
                self._worker_id,
                self._lease_deadline(),
                BidDocumentType.TENDER_DOCUMENT,
            )
        if extraction is None:
            return False

        stop = asyncio.Event()
        heartbeat = asyncio.create_task(
            self._maintain_lease(extraction.id, extraction.generation, stop)
        )
        try:
            async with self._session_factory() as session:
                handler = RunBidDeviceLibraryExtractionHandler(
                    document_repository=SqlAlchemyBidDocumentRepository(session),
                    section_repository=SqlAlchemyBidDocumentSectionAnalysisRepository(session),
                    library_repository=SqlAlchemyBidDeviceLibraryRepository(session),
                    artifact_reader=self._artifact_reader,
                    typography_extractor=self._typography_extractor,
                    llm=self._llm,
                    vision=self._vision,
                    visual_image_preparer=self._visual_image_preparer,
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
                "Bid device library extraction failed",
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
                # 数据库不可用时不伪造 FAILED；租约自然过期后由任一 Worker 重领。
                LOGGER.exception("Bid device library worker persistence failure")
                handled = False
            except Exception:
                # 未分类异常不记录正文或原始异常；保留 EXTRACTING 等待租约过期重领。
                LOGGER.error("Bid device library worker encountered an unexpected failure")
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


def build_bid_device_library_worker(settings: Settings) -> BidDeviceLibraryWorker:
    missing_model_settings: list[str] = []
    if settings.deepseek_api_key is None:
        missing_model_settings.append("DEEPSEEK_API_KEY")
    for setting_name, value in (
        ("VISION_BASE_URL", settings.vision_base_url),
        ("VISION_API_KEY", settings.vision_api_key),
        ("VISION_MODEL", settings.vision_model),
    ):
        if value is None:
            missing_model_settings.append(setting_name)
    if missing_model_settings:
        raise RuntimeError(
            ", ".join(missing_model_settings)
            + " must be configured for bid device worker"
        )
    # 上述检查完成后，三个视觉连接字段均已收窄为非空；错误信息只列配置名，
    # 不会把 SecretStr 的原值写入日志或异常。
    assert settings.vision_base_url is not None
    assert settings.vision_api_key is not None
    assert settings.vision_model is not None
    storage = build_minio_object_storage(settings)
    pdf_table_renderer = PdfiumTenderTableRenderer(
        render_dpi=settings.vision_render_dpi,
        max_image_bytes=settings.vision_max_image_bytes,
    )
    return BidDeviceLibraryWorker(
        session_factory=get_session_factory(),
        artifact_reader=MinioBidDocumentArtifactReader(
            storage=storage,
            spooled_memory_bytes=settings.bid_device_spooled_memory_bytes,
            max_artifact_bytes=settings.bid_device_max_artifact_bytes,
        ),
        typography_extractor=FormatRoutingTenderTypographyExtractor(),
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
        vision=OpenAICompatibleBidTableVision(
            base_url=settings.vision_base_url,
            api_key=settings.vision_api_key,
            model=settings.vision_model,
            renderer=pdf_table_renderer,
            timeout_seconds=settings.vision_timeout_seconds,
            max_retries=settings.vision_max_retries,
            retry_backoff_seconds=settings.vision_retry_backoff_seconds,
            max_output_tokens=settings.vision_max_output_tokens,
            max_images_per_request=settings.vision_max_images_per_request,
        ),
        visual_image_preparer=BidTableVisualImagePreparer(
            pdf_renderer=pdf_table_renderer,
            docx_pdf_renderer=PdfiumIsolatedTableRenderer(
                render_dpi=settings.vision_render_dpi,
                max_image_bytes=settings.vision_max_image_bytes,
            ),
            converter=LibreOfficeDocxToPdfConverter(
                executable=settings.docx_table_converter_executable,
                timeout_seconds=settings.docx_table_conversion_timeout_seconds,
                max_pdf_bytes=settings.docx_table_pdf_max_bytes,
            ),
        ),
        poll_interval_seconds=settings.bid_device_worker_poll_interval_seconds,
        lease_seconds=settings.bid_device_worker_lease_seconds,
        heartbeat_seconds=settings.bid_device_worker_heartbeat_seconds,
        prompt_batch_characters=settings.bid_device_prompt_batch_characters,
        fact_batch_max_fields=settings.bid_device_fact_batch_max_fields,
    )


def main() -> None:
    asyncio.run(build_bid_device_library_worker(get_settings()).run_forever())


if __name__ == "__main__":
    main()
