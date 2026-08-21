"""产品文档「上传 → 产品数量判定 → 型号-内容判定」的端到端测试。

上传真实 PDF 或 DOCX，在进程内执行完整判定流水线：
1. 产品数量判定（单产品/多型号判定）：使用真实 LLM 判定 SINGLE/MULTIPLE/
   UNKNOWN，型号白名单来自该阶段的真实判定结果，无需手动输入型号；
2. 父结论为 MULTIPLE 时，自动创建独立的型号-内容判定（逐块型号适用范围）
   任务，解析文档后逐标题用程序确定性匹配提取型号、逐正文调用 LLM 判别
   具体型号，保存派生 JSON。

token 消耗只统计型号-内容判定阶段（正文型号判定；标题型号由程序提取，
不调用 LLM）：
产品数量判定阶段使用不统计的原始分析器执行，其 token 不计入本测试结果。
若需单独统计产品数量判定阶段的 token，请运行
``tests/integration/test_product_document_scope_e2e.py``。

输出：控制台打印产品数量判定结果、型号-内容判定派生 JSON 逐块适用型号
（便于人工核对），以及型号-内容判定阶段的 DeepSeek token 用量（输入/
输出/合计，并按调用用途分组）。

PDF 与 DOCX 是两个独立测试（test_upload_pdf_and_print_model_scope_tokens /
test_upload_docx_and_print_model_scope_tokens），各自读取格式专用环境变量，
按文档格式使用不同的解析器：
- PDF：MinerU 解析；
- DOCX：本地 python-docx 与 OOXML 解析器。

运行前提（与 doc/产品文档型号判定.md 一致）：
- PostgreSQL、MinIO 已启动，数据库迁移已执行；
- PDF 测试还需可访问互联网，且 .env 配置 MINERU_API_TOKEN；
- .env 中配置了 DEEPSEEK_API_KEY；
- 请先停止 product_scope_worker 与 product_model_scope_worker，本测试在
  进程内直接执行流水线，避免与 Worker 争抢任务；
- 测试文档必须是包含多个具体型号的产品说明书，否则产品数量判定无法得出
  MULTIPLE，型号-内容判定不会执行。

用法（每个测试在未设置对应环境变量时自动跳过）：
    $env:RUN_INTEGRATION_TESTS=1
    $env:MODEL_SCOPE_TEST_PDF="D:\\docs\\multi-model.pdf"    # 仅 PDF 测试
    $env:MODEL_SCOPE_TEST_DOCX="D:\\docs\\multi-model.docx"  # 仅 DOCX 测试
    .\\.venv\\Scripts\\python.exe -m pytest tests/integration/test_product_model_scope_token_e2e.py -s -v

注意：
- 旧通用变量 MODEL_SCOPE_TEST_DOCUMENT 仍作为回退使用：两个测试都会
  检查它，但只接受扩展名匹配的文档（一个通用变量只触发其中一个测试）。
- 同时设置 PDF 与 DOCX 变量时，两个测试会依次执行。

可选环境变量：
- MODEL_SCOPE_TEST_TIMEOUT_SECONDS：整条流水线超时（默认 1800 秒）。
- MODEL_SCOPE_TEST_MAX_ATTEMPTS：外部依赖失败时的最大尝试次数（默认 3）。

重复运行同一文件会复用文档和父分析记录，删除并重建型号判定任务后重新
执行流水线覆盖结果。
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePath
from uuid import UUID

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import Headers, UploadFile

from app.agents.product_model_scope_output_schemas import (
    BodyScopeInputBlock,
    BodyScopeOutput,
)
from app.application.classify_product_document_scope import (
    RunProductScopeAnalysisHandler,
    StartProductScopeAnalysisHandler,
)
from app.application.classify_product_model_scope import (
    RunProductModelScopeAnalysisHandler,
)
from app.application.ingest_document import (
    UploadProductDocumentCommand,
    UploadProductDocumentHandler,
)
from app.application.ports.document_parser import DocumentParser
from app.domain.product_document_scope import (
    ProductScopeAnalysis,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)
from app.domain.product_model_scope import (
    ProductModelScopeAnalysis,
    ProductModelScopeAnalysisStatus,
    ScopedDocumentIR,
    normalized_model_key,
)
from app.infrastructure.db.models.product_model_scope import (
    ProductModelScopeAnalysisModel,
)
from app.infrastructure.db.repositories.ori_document_repository import (
    SqlAlchemyOriDocumentRepository,
)
from app.infrastructure.db.repositories.product_model_scope_analysis_repository import (
    SqlAlchemyProductModelScopeAnalysisRepository,
)
from app.infrastructure.db.repositories.product_scope_analysis_repository import (
    SqlAlchemyProductScopeAnalysisRepository,
)
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.llm.deepseek_product_model_scope_analyzer import (
    DeepSeekProductModelScopeAnalyzer,
)
from app.infrastructure.llm.deepseek_product_scope_analyzer import (
    DeepSeekProductScopeAnalyzer,
)
from app.infrastructure.parsing.docx_document_parser import DocxDocumentParser
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_parser import MinerUDocumentParser
from app.infrastructure.storage.minio_factory import build_minio_object_storage
from app.infrastructure.storage.product_model_scope_artifact_store import (
    MinioProductModelScopeArtifactStore,
)
from app.shared.config import Settings, get_settings
from app.shared.constants import (
    DOCX_FILE_EXTENSION,
    DOCX_MEDIA_TYPE,
    PDF_FILE_EXTENSION,
    PDF_MEDIA_TYPE,
)
from app.shared.exceptions import ObjectStorageUnavailableError


RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
PDF_PATH_ENVIRONMENT_VARIABLE = "MODEL_SCOPE_TEST_PDF"
DOCX_PATH_ENVIRONMENT_VARIABLE = "MODEL_SCOPE_TEST_DOCX"
GENERIC_DOCUMENT_PATH_ENVIRONMENT_VARIABLE = "MODEL_SCOPE_TEST_DOCUMENT"
TIMEOUT_ENVIRONMENT_VARIABLE = "MODEL_SCOPE_TEST_TIMEOUT_SECONDS"
ATTEMPTS_ENVIRONMENT_VARIABLE = "MODEL_SCOPE_TEST_MAX_ATTEMPTS"
DEFAULT_PIPELINE_TIMEOUT_SECONDS = 30 * 60
DEFAULT_PIPELINE_MAX_ATTEMPTS = 3
STATUS_POLL_INTERVAL_SECONDS = 2.0
CLAIM_LEASE_SECONDS = 10 * 60
E2E_WORKER_ID = "model-scope-token-e2e"

# 与 product_scope_worker / product_model_scope_worker 保持一致：
# 这些异常属于任务失败而非业务未知。
KNOWN_PIPELINE_FAILURES = (
    httpx.HTTPError,
    TimeoutError,
    ValueError,
    RuntimeError,
    ObjectStorageUnavailableError,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv(RUN_INTEGRATION_TESTS_ENVIRONMENT_VARIABLE) != "1",
        reason="Set RUN_INTEGRATION_TESTS=1 with local PostgreSQL configuration.",
    ),
]


class TokenUsageCollector:
    """累计一次型号-内容判定流水线消耗的 DeepSeek token。

    数据来自每次成功响应体的 ``usage`` 字段（官方计费口径）；
    重试失败等不含 usage 的响应不计入统计。产品数量判定阶段使用不统计的
    分析器，因此本收集器只包含型号-内容判定阶段的调用。
    """

    def __init__(self) -> None:
        self._records: list[tuple[str, int, int, int]] = []

    def record(
        self,
        *,
        purpose: str,
        prompt_tokens: int,
        completion_tokens: int,
        input_characters: int,
    ) -> None:
        self._records.append((purpose, prompt_tokens, completion_tokens, input_characters))

    @property
    def call_count(self) -> int:
        return len(self._records)

    @property
    def prompt_tokens(self) -> int:
        return sum(record[1] for record in self._records)

    @property
    def completion_tokens(self) -> int:
        return sum(record[2] for record in self._records)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def per_purpose_summary(self) -> list[tuple[str, int, int, int, int]]:
        """按调用用途汇总为 (用途, 调用次数, 输入token, 输出token, 输入字符)。"""
        grouped: dict[str, list[int]] = {}
        for purpose, prompt_tokens, completion_tokens, input_characters in self._records:
            counts = grouped.setdefault(purpose, [0, 0, 0, 0])
            counts[0] += 1
            counts[1] += prompt_tokens
            counts[2] += completion_tokens
            counts[3] += input_characters
        return [
            (purpose, *counts) for purpose, counts in grouped.items()
        ]


class TokenCountingDeepSeekModelScopeAnalyzer(DeepSeekProductModelScopeAnalyzer):
    """在型号-内容判定分析器上统计每次 DeepSeek 调用的 token 用量。

    标题型号由程序确定性匹配提取、不调用 LLM，因此本统计只包含正文型号
    判定的调用；用"当前调用用途"标签区分各次响应（当前仅正文判定）。
    """

    def __init__(self, collector: TokenUsageCollector, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._collector = collector
        self._current_purpose = "正文型号判定"

    async def classify_body_scope(
        self,
        *,
        heading: str | None,
        inherited_models: tuple[str, ...],
        all_models: tuple[str, ...],
        blocks: tuple[BodyScopeInputBlock, ...],
        allow_need_more: bool,
    ) -> BodyScopeOutput:
        self._current_purpose = "正文型号判定"
        return await super().classify_body_scope(
            heading=heading,
            inherited_models=inherited_models,
            all_models=all_models,
            blocks=blocks,
            allow_need_more=allow_need_more,
        )

    async def _post(self, payload: dict[str, object]) -> httpx.Response:
        response = await super()._post(payload)
        self._record_usage(response, payload)
        return response

    def _record_usage(
        self,
        response: httpx.Response,
        payload: dict[str, object],
    ) -> None:
        try:
            body = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return
        usage = body.get("usage")
        if not isinstance(usage, dict):
            return
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            input_characters = 0
        else:
            # 累计 system + user 两条 prompt 的字符数，便于估算输入规模。
            input_characters = sum(
                len(str(message.get("content") or ""))
                for message in messages
                if isinstance(message, dict)
            )
        self._collector.record(
            purpose=self._current_purpose,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            input_characters=input_characters,
        )


class TestProductModelScopeTokenE2E:
    """PDF 与 DOCX 分开执行完整流水线，在控制台输出派生块与型号判定 token 用量。"""

    def test_upload_pdf_and_print_model_scope_tokens(self) -> None:
        """PDF 端到端：产品数量判定后逐标题程序提取型号、逐正文调用 LLM。"""
        document_path = _document_path_for_extension(PDF_FILE_EXTENSION)
        if document_path is None:
            pytest.skip("Set MODEL_SCOPE_TEST_PDF to a real PDF path")
        settings = get_settings()
        if settings.deepseek_api_key is None:
            pytest.skip("DEEPSEEK_API_KEY is not configured in .env")
        if settings.mineru_api_token is None:
            pytest.skip("MINERU_API_TOKEN is not configured in .env")
        storage = build_minio_object_storage(settings)
        parser = MinerUDocumentParser(
            storage=storage,
            client=MinerUApiClient(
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
            ),
        )
        asyncio.run(
            _run_full_pipeline_e2e(
                document_path=document_path,
                media_type=PDF_MEDIA_TYPE,
                settings=settings,
                parser=parser,
                requires_mineru=True,
            )
        )

    def test_upload_docx_and_print_model_scope_tokens(self) -> None:
        """DOCX 端到端：产品数量判定后逐标题程序提取型号、逐正文调用 LLM。"""
        document_path = _document_path_for_extension(DOCX_FILE_EXTENSION)
        if document_path is None:
            pytest.skip("Set MODEL_SCOPE_TEST_DOCX to a real DOCX path")
        settings = get_settings()
        if settings.deepseek_api_key is None:
            pytest.skip("DEEPSEEK_API_KEY is not configured in .env")
        parser = DocxDocumentParser(storage=build_minio_object_storage(settings))
        asyncio.run(
            _run_full_pipeline_e2e(
                document_path=document_path,
                media_type=DOCX_MEDIA_TYPE,
                settings=settings,
                parser=parser,
                requires_mineru=False,
            )
        )


async def _run_full_pipeline_e2e(
    *,
    document_path: Path,
    media_type: str,
    settings: Settings,
    parser: DocumentParser,
    requires_mineru: bool,
) -> None:
    """执行完整流水线：上传 → 产品数量判定 → 型号-内容判定，并打印 token 用量。

    产品数量判定阶段使用不统计的 DeepSeekProductScopeAnalyzer；型号-内容
    判定阶段使用 TokenCountingDeepSeekModelScopeAnalyzer，因此统计结果
    只包含型号-内容判定的消耗量。
    """
    session_factory = get_session_factory()
    storage = build_minio_object_storage(settings)
    product_scope_analyzer = DeepSeekProductScopeAnalyzer(
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.deepseek_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )
    token_usage = TokenUsageCollector()
    model_scope_analyzer = TokenCountingDeepSeekModelScopeAnalyzer(
        collector=token_usage,
        base_url=settings.deepseek_base_url,
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_retries=settings.deepseek_max_retries,
        retry_backoff_seconds=settings.deepseek_retry_backoff_seconds,
        max_output_tokens=settings.deepseek_max_output_tokens,
        max_input_characters=settings.deepseek_max_input_characters,
    )
    artifact_store = MinioProductModelScopeArtifactStore(
        storage=storage,
        spooled_memory_bytes=settings.model_scope_spooled_memory_bytes,
        max_artifact_bytes=settings.model_scope_max_artifact_bytes,
    )

    _print_header(document_path, requires_mineru)

    timeout_seconds = float(
        os.getenv(
            TIMEOUT_ENVIRONMENT_VARIABLE,
            str(DEFAULT_PIPELINE_TIMEOUT_SECONDS),
        )
    )
    max_attempts = int(
        os.getenv(
            ATTEMPTS_ENVIRONMENT_VARIABLE,
            str(DEFAULT_PIPELINE_MAX_ATTEMPTS),
        )
    )

    # 1. 上传文档并幂等创建父分析任务。
    async with session_factory() as session:
        upload_handler = UploadProductDocumentHandler(
            repository=SqlAlchemyOriDocumentRepository(session),
            object_storage=storage,
            max_upload_size_bytes=settings.product_document_max_upload_size_bytes,
            upload_chunk_size_bytes=settings.product_document_upload_chunk_size_bytes,
        )
        with document_path.open("rb") as document_file:
            upload_file = UploadFile(
                filename=document_path.name,
                file=document_file,
                headers=Headers({"content-type": media_type}),
            )
            uploaded = await upload_handler.execute(
                UploadProductDocumentCommand(file=upload_file)
            )
        document = uploaded.document
        parent = await StartProductScopeAnalysisHandler(
            SqlAlchemyOriDocumentRepository(session),
            SqlAlchemyProductScopeAnalysisRepository(session),
        ).execute(document.id)

    _print("文档已就绪")
    _print(f"  document_id: {document.id}")
    _print(f"  file_name: {document.file_name}")
    _print(f"  version: {document.version}")
    _print("分析任务已创建")
    _print(f"  parent_analysis_id: {parent.id}")

    if parent.status not in {
        ProductScopeAnalysisStatus.QUEUED,
        ProductScopeAnalysisStatus.COMPLETED,
        ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW,
        ProductScopeAnalysisStatus.FAILED,
    }:
        # 非终态且非 QUEUED 说明任务正被其他执行者（如未停止的 Worker）处理。
        raise AssertionError(
            "分析任务正被其他执行者领取，请先停止 product_scope_worker 再运行本测试"
        )

    # 2. 重复运行支持：删除旧型号判定任务，产品数量判定完成后自动重建。
    async with session_factory() as session:
        async with session.begin():
            await session.execute(
                delete(ProductModelScopeAnalysisModel).where(
                    ProductModelScopeAnalysisModel.product_scope_analysis_id
                    == parent.id
                )
            )

    # 3. 产品数量判定（真实 LLM；token 不计入统计）。
    _print("开始执行产品数量判定（该阶段 token 不计入统计）…")
    parent_last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        parent_last_error = None
        if attempt > 1:
            _print(f"第 {attempt} 次尝试（外部依赖失败自动重试）…")
        watcher = asyncio.create_task(_watch_parent_status(session_factory, parent.id))
        try:
            async with session_factory() as session:
                parent_handler = RunProductScopeAnalysisHandler(
                    SqlAlchemyOriDocumentRepository(session),
                    SqlAlchemyProductScopeAnalysisRepository(session),
                    parser,
                    product_scope_analyzer,
                )
                await asyncio.wait_for(
                    parent_handler.execute(parent.id), timeout_seconds
                )
            async with session_factory() as session:
                refreshed_parent = await SqlAlchemyProductScopeAnalysisRepository(
                    session
                ).get_by_id(parent.id)
            if refreshed_parent is None:
                raise AssertionError("产品数量判定记录意外丢失")
            parent = refreshed_parent
        except asyncio.TimeoutError:
            raise AssertionError(
                f"产品数量判定超过 {timeout_seconds:.0f} 秒未结束，"
                "请检查解析服务是否正常"
            ) from None
        except KNOWN_PIPELINE_FAILURES as error:
            parent_last_error = error
            _print(f"  ⚠ 第 {attempt} 次尝试失败: {type(error).__name__}: {error}")
            async with session_factory() as session:
                repository = SqlAlchemyProductScopeAnalysisRepository(session)
                await repository.mark_failed(parent.id, type(error).__name__)
                if attempt < max_attempts:
                    # 与 retry 接口语义一致：FAILED 任务重新入队后从头执行。
                    await repository.retry_failed(parent.id)
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        if parent_last_error is None:
            break

    if parent_last_error is not None:
        _print(_failure_hint(parent_last_error))
        raise AssertionError(
            f"产品数量判定失败（{type(parent_last_error).__name__}: "
            f"{parent_last_error}）"
        ) from parent_last_error

    _print_parent_result(parent)
    if parent.final_decision is not ProductScopeDecision.MULTIPLE:
        raise AssertionError(
            f"产品数量判定结论为 {parent.final_decision.value}，不是 MULTIPLE；"
            "请更换包含多个具体型号的产品说明书"
        )

    # 4. 获取型号-内容判定任务（由父 complete() 在同一事务中自动创建）。
    async with session_factory() as session:
        task = await SqlAlchemyProductModelScopeAnalysisRepository(
            session
        ).get_by_product_scope_analysis_id(parent.id)
    if task is None:
        raise AssertionError("MULTIPLE 父结论未创建型号判定任务")

    _print("型号判定任务已创建")
    _print(f"  task_id: {task.id}")
    _print(f"  型号白名单（来自产品数量判定）: {', '.join(task.models)}")
    _print("开始执行型号-内容判定（该阶段 token 计入统计）…")

    # 5. 型号-内容判定（真实 LLM；token 计入统计）。
    started = datetime.now(UTC)
    task_last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        task_last_error = None
        if attempt > 1:
            _print(f"第 {attempt} 次尝试（外部依赖失败自动重试）…")
        async with session_factory() as session:
            claimed = await SqlAlchemyProductModelScopeAnalysisRepository(
                session
            ).claim_next(
                E2E_WORKER_ID,
                datetime.now(UTC) + timedelta(seconds=CLAIM_LEASE_SECONDS),
            )
        if claimed is None:
            raise AssertionError(
                "没有可领取的型号判定任务，请确认已停止 product_model_scope_worker"
            )
        if claimed.id != task.id:
            raise AssertionError(
                "领取到的不是本次创建的型号判定任务，请确认没有其他 QUEUED 任务"
            )
        watcher = asyncio.create_task(_watch_model_scope_status(session_factory, task.id))
        try:
            async with session_factory() as session:
                handler = RunProductModelScopeAnalysisHandler(
                    SqlAlchemyOriDocumentRepository(session),
                    SqlAlchemyProductScopeAnalysisRepository(session),
                    SqlAlchemyProductModelScopeAnalysisRepository(session),
                    parser,
                    model_scope_analyzer,
                    artifact_store,
                )
                await asyncio.wait_for(handler.execute(task.id), timeout_seconds)
        except asyncio.TimeoutError:
            raise AssertionError(
                f"流水线超过 {timeout_seconds:.0f} 秒未结束，请检查解析服务是否正常"
            ) from None
        except KNOWN_PIPELINE_FAILURES as error:
            # 与 Worker 一致：仅保存异常类型；控制台打印完整消息便于定位。
            task_last_error = error
            _print(f"  ⚠ 第 {attempt} 次尝试失败: {type(error).__name__}: {error}")
            async with session_factory() as session:
                repository = SqlAlchemyProductModelScopeAnalysisRepository(session)
                await repository.mark_failed(task.id, type(error).__name__)
                if attempt < max_attempts:
                    # 与 retry 接口语义一致：FAILED 任务重新入队后从头执行。
                    await repository.retry_failed(task.id)
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        if task_last_error is None:
            break

    if task_last_error is not None:
        _print(_failure_hint(task_last_error))
        raise AssertionError(
            f"型号判定失败（{type(task_last_error).__name__}: {task_last_error}）"
        ) from task_last_error

    elapsed_seconds = (datetime.now(UTC) - started).total_seconds()
    async with session_factory() as session:
        result = await SqlAlchemyProductModelScopeAnalysisRepository(
            session
        ).get_by_id(task.id)
    if result is None:
        raise AssertionError("型号判定记录意外丢失")
    _print_result(result, elapsed_seconds, token_usage)
    scoped = await _load_scoped_document(artifact_store, result)
    _print_scoped_document(scoped)
    _assert_model_scope_result(result, scoped, token_usage)


async def _watch_parent_status(
    session_factory: async_sessionmaker[AsyncSession],
    analysis_id: UUID,
) -> None:
    """轮询父分析持久化状态并在控制台打印阶段迁移。"""
    last_status: ProductScopeAnalysisStatus | None = None
    while True:
        async with session_factory() as session:
            analysis = await SqlAlchemyProductScopeAnalysisRepository(
                session
            ).get_by_id(analysis_id)
        status = analysis.status if analysis is not None else None
        if status is not None and status is not last_status:
            _print(f"  产品数量判定阶段 → {status.value}")
            last_status = status
        if status in {
            ProductScopeAnalysisStatus.COMPLETED,
            ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW,
            ProductScopeAnalysisStatus.FAILED,
        }:
            return
        await asyncio.sleep(STATUS_POLL_INTERVAL_SECONDS)


async def _watch_model_scope_status(
    session_factory: async_sessionmaker[AsyncSession],
    analysis_id: UUID,
) -> None:
    """轮询型号判定任务持久化状态并在控制台打印状态迁移。"""
    last_status: ProductModelScopeAnalysisStatus | None = None
    while True:
        async with session_factory() as session:
            analysis = await SqlAlchemyProductModelScopeAnalysisRepository(
                session
            ).get_by_id(analysis_id)
        status = analysis.status if analysis is not None else None
        if status is not None and status is not last_status:
            _print(f"  型号判定阶段 → {status.value}")
            last_status = status
        if status in {
            ProductModelScopeAnalysisStatus.COMPLETED,
            ProductModelScopeAnalysisStatus.FAILED,
        }:
            return
        await asyncio.sleep(STATUS_POLL_INTERVAL_SECONDS)


async def _load_scoped_document(
    artifact_store: MinioProductModelScopeArtifactStore,
    result: ProductModelScopeAnalysis,
) -> ScopedDocumentIR:
    """从 MinIO 下载派生 JSON 并还原为不可变派生文档。"""
    if result.result_object_key is None:
        raise AssertionError("COMPLETED 型号判定任务缺少结果对象键")
    stream = await artifact_store.open_result(result.result_object_key)
    try:
        payload = json.load(stream)
        return ScopedDocumentIR.model_validate(payload)
    finally:
        stream.close()


def _print_parent_result(parent: ProductScopeAnalysis) -> None:
    _print_separator()
    _print("产品数量判定结果")
    _print(f"  状态: {parent.status.value}")
    _print(f"  机器结论: {parent.machine_decision.value}")
    _print(f"  最终结论: {parent.final_decision.value}")
    _print(
        "  来源阶段: "
        f"{parent.source_stage.value if parent.source_stage is not None else '-'}"
    )
    _print("  判定产品:")
    if parent.products:
        for index, product in enumerate(parent.products, start=1):
            _print(
                f"    {index}. 产品名称: {product.name or '-'}  "
                f"型号: {product.model or '-'}"
            )
    else:
        _print("    （无）")


def _print_result(
    result: ProductModelScopeAnalysis,
    elapsed_seconds: float,
    token_usage: TokenUsageCollector,
) -> None:
    _print_separator()
    _print("型号-内容判定结果")
    _print(f"  状态: {result.status.value}")
    _print(f"  型号白名单: {', '.join(result.models)}")
    if result.result_object_key is not None:
        _print(f"  结果对象: {result.result_object_key}")
    if result.error_code is not None:
        _print(f"  错误代码: {result.error_code}")
    _print(f"  耗时: {elapsed_seconds:.1f} 秒")
    if token_usage.call_count:
        _print(
            f"  消耗 Token（仅型号-内容判定，不含产品数量判定）: "
            f"调用 {token_usage.call_count} 次，"
            f"输入 {token_usage.prompt_tokens} / 输出 {token_usage.completion_tokens}"
            f" / 合计 {token_usage.total_tokens}"
        )
        for purpose, count, prompt_tokens, completion_tokens, input_characters in (
            token_usage.per_purpose_summary()
        ):
            _print(
                f"    {purpose}: {count} 次, "
                f"输入 {prompt_tokens} / 输出 {completion_tokens} "
                f"（约 {input_characters} 字符）"
            )
    else:
        _print("  消耗 Token: 本阶段无 LLM 调用（标题型号由程序提取，正文未命中白名单型号）")
    _print("排障信息")
    _print(f"  task_id: {result.id}")


def _print_scoped_document(scoped: ScopedDocumentIR) -> None:
    _print_separator()
    _print("派生 JSON 逐块适用型号（便于人工核对）")
    total_blocks = sum(len(page.blocks) for page in scoped.pages)
    _print(f"  页面/结构单元数: {len(scoped.pages)}，内容块数: {total_blocks}")
    for page_index, page in enumerate(scoped.pages, start=1):
        _print(f"  --- 页面/结构单元 {page_index} ---")
        for block in page.blocks:
            _print(
                f"  [{block.type.value}] "
                f"适用型号={','.join(block.applicable_models)} "
                f"| {_truncate(block.text)}"
            )


def _assert_model_scope_result(
    result: ProductModelScopeAnalysis,
    scoped: ScopedDocumentIR,
    token_usage: TokenUsageCollector,
) -> None:
    if result.status is ProductModelScopeAnalysisStatus.FAILED:
        raise AssertionError(f"型号判定任务失败（{result.error_code}）")
    assert result.status is ProductModelScopeAnalysisStatus.COMPLETED
    if result.result_object_key is None:
        raise AssertionError("COMPLETED 任务必须保存派生结果对象键")
    # 标题型号由程序确定性提取、不调用 LLM；正文只有在命中白名单型号时才
    # 调用 LLM。因此 LLM 调用数可能为 0（型号只出现在标题/表格时），不再
    # 硬性要求至少一次调用。
    expected = {normalized_model_key(model) for model in result.models}
    assert {normalized_model_key(model) for model in scoped.models} == expected
    for page in scoped.pages:
        for block in page.blocks:
            block_models = {
                normalized_model_key(model) for model in block.applicable_models
            }
            if not block_models.issubset(expected):
                raise AssertionError(
                    f"块 {block.id} 出现白名单外型号: {block.applicable_models}"
                )


def _document_path_for_extension(extension: str) -> Path | None:
    """按扩展名挑选测试文档：格式专用变量优先，通用变量仅接受扩展名匹配的文档。"""
    format_variable = (
        PDF_PATH_ENVIRONMENT_VARIABLE
        if extension == PDF_FILE_EXTENSION
        else DOCX_PATH_ENVIRONMENT_VARIABLE
    )
    for environment_variable in (
        format_variable,
        GENERIC_DOCUMENT_PATH_ENVIRONMENT_VARIABLE,
    ):
        value = os.getenv(environment_variable)
        if not value:
            continue
        document_path = Path(value)
        if not document_path.is_file():
            pytest.fail(f"测试文档不存在: {document_path}")
        if document_path.suffix.lower() != extension:
            if environment_variable == format_variable:
                pytest.fail(
                    f"{format_variable} 必须指向 {extension} 文档: {document_path}"
                )
            continue  # 通用变量扩展名不匹配时交给另一个格式的测试处理
        return document_path
    return None


def _print_header(document_path: Path, requires_mineru: bool) -> None:
    _print_separator()
    _print("产品文档「上传 → 产品数量判定 → 型号-内容判定」· 端到端测试")
    _print("token 统计只覆盖型号-内容判定阶段（不含产品数量判定）")
    _print(f"  文档: {document_path}")
    if requires_mineru:
        _print(
            "  请确认 PostgreSQL/MinIO 已启动、官方 MinerU API 可访问，"
            "且 Worker 均未运行"
        )
    else:
        _print(
            "  请确认 PostgreSQL/MinIO 已启动且 Worker 均未运行"
            "（DOCX 本地解析，无需 MinerU）"
        )
    _print_separator()


def _failure_hint(error: Exception) -> str:
    """按异常类型输出外部依赖故障的定位提示。"""
    if isinstance(error, RuntimeError):
        return (
            "  提示: 如为 MinerU 任务失败，请检查官方 API Token、额度、"
            "远程服务状态和网络连通性"
        )
    if isinstance(error, ValueError):
        return (
            "  提示: LLM 返回了无法解析的响应。若每次重试都失败，"
            "请检查 DeepSeek 模型/端点是否稳定支持 json_object 输出"
        )
    return f"  提示: 外部依赖异常（{type(error).__name__}），请检查相关服务状态"


def _truncate(text: str, limit: int = 120) -> str:
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else collapsed[:limit] + "…"


def _print_separator() -> None:
    _print("=" * 60)


def _print(text: str) -> None:
    print(text, flush=True)
