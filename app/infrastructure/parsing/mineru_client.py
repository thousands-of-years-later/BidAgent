from __future__ import annotations

import asyncio
import io
import json
import time
import zipfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, BinaryIO
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import SecretStr

from app.domain.ori_document import DocumentFormat
from app.shared.constants import (
    DEFAULT_DOWNLOAD_CHUNK_SIZE_BYTES,
    DEFAULT_MINERU_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_MINERU_ENABLE_FORMULA,
    DEFAULT_MINERU_ENABLE_TABLE,
    DEFAULT_MINERU_IS_OCR,
    DEFAULT_MINERU_LANGUAGE,
    DEFAULT_MINERU_MAX_RETRIES,
    DEFAULT_MINERU_MAX_RESULT_BYTES,
    DEFAULT_MINERU_MODEL_VERSION,
    DEFAULT_MINERU_POLL_INTERVAL_SECONDS,
    DEFAULT_MINERU_READ_TIMEOUT_SECONDS,
    DEFAULT_MINERU_RETRY_BACKOFF_SECONDS,
    DEFAULT_MINERU_TASK_TIMEOUT_SECONDS,
    DEFAULT_MINERU_UPLOAD_TIMEOUT_SECONDS,
)


MINERU_FILE_URLS_PATH = "/file-urls/batch"
MINERU_BATCH_RESULTS_PATH = "/extract-results/batch"
MINERU_OFFICIAL_API_PARSER_VERSION = "official-api-v4"
MINERU_API_SUCCESS_CODE = 0
MINERU_COMPLETED_STATUS = "done"
MINERU_FAILED_STATUS = "failed"
MINERU_PENDING_STATUSES = frozenset(
    {"waiting-file", "pending", "running", "converting"}
)
MINERU_RETRYABLE_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
MINERU_CONTENT_LIST_SUFFIX = "_content_list.json"
MINERU_CONTENT_LIST_FILE_NAME = "content_list.json"
MINERU_MIDDLE_JSON_SUFFIX = "_middle.json"
MINERU_LAYOUT_JSON_FILE_NAME = "layout.json"
SUPPORTED_REMOTE_DOCUMENT_FORMATS = frozenset(
    {DocumentFormat.PDF, DocumentFormat.DOCX}
)


@dataclass(frozen=True, slots=True)
class MinerUParseResult:
    """官方 MinerU ZIP 中的原始 JSON 与可审计解析器元数据。"""

    middle_json: dict[str, Any]
    content_list: list[dict[str, Any]]
    parser_version: str
    parser_backend: str


class _AsyncBinaryStream(httpx.AsyncByteStream):
    """把可 seek 的同步临时文件转换成 httpx 异步裸字节流。"""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            chunk = await asyncio.to_thread(
                self._stream.read,
                DEFAULT_DOWNLOAD_CHUNK_SIZE_BYTES,
            )
            if not chunk:
                return
            yield chunk


class MinerUApiClient:
    """MinerU 官方精准解析 API v4 的单文件异步客户端。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_token: SecretStr,
        client: httpx.AsyncClient | None = None,
        model_version: str = DEFAULT_MINERU_MODEL_VERSION,
        language: str = DEFAULT_MINERU_LANGUAGE,
        is_ocr: bool = DEFAULT_MINERU_IS_OCR,
        enable_formula: bool = DEFAULT_MINERU_ENABLE_FORMULA,
        enable_table: bool = DEFAULT_MINERU_ENABLE_TABLE,
        connect_timeout_seconds: float = DEFAULT_MINERU_CONNECT_TIMEOUT_SECONDS,
        read_timeout_seconds: float = DEFAULT_MINERU_READ_TIMEOUT_SECONDS,
        upload_timeout_seconds: float = DEFAULT_MINERU_UPLOAD_TIMEOUT_SECONDS,
        poll_interval_seconds: float = DEFAULT_MINERU_POLL_INTERVAL_SECONDS,
        task_timeout_seconds: float = DEFAULT_MINERU_TASK_TIMEOUT_SECONDS,
        max_result_bytes: int = DEFAULT_MINERU_MAX_RESULT_BYTES,
        max_retries: int = DEFAULT_MINERU_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_MINERU_RETRY_BACKOFF_SECONDS,
    ) -> None:
        token_value = api_token.get_secret_value().strip()
        if not token_value:
            raise ValueError("MinerU API token must not be blank")
        if not base_url.strip():
            raise ValueError("MinerU API base URL must not be blank")
        if not model_version.strip():
            raise ValueError("MinerU model version must not be blank")
        if not language.strip():
            raise ValueError("MinerU language must not be blank")

        self._base_url = base_url.rstrip("/")
        self._authorization_header = f"Bearer {token_value}"
        self._client = client
        self._model_version = model_version
        self._language = language
        self._is_ocr = is_ocr
        self._enable_formula = enable_formula
        self._enable_table = enable_table
        self._request_timeout = httpx.Timeout(
            connect=connect_timeout_seconds,
            read=read_timeout_seconds,
            write=read_timeout_seconds,
            pool=connect_timeout_seconds,
        )
        self._upload_timeout = httpx.Timeout(
            connect=connect_timeout_seconds,
            read=read_timeout_seconds,
            write=upload_timeout_seconds,
            pool=connect_timeout_seconds,
        )
        self._poll_interval_seconds = poll_interval_seconds
        self._task_timeout_seconds = task_timeout_seconds
        self._max_result_bytes = max_result_bytes
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds

    async def parse_document(
        self,
        file_name: str,
        stream: BinaryIO,
        file_format: DocumentFormat,
    ) -> MinerUParseResult:
        """上传一个文档、轮询完成状态并验证官方结构化 ZIP。"""
        if file_format not in SUPPORTED_REMOTE_DOCUMENT_FORMATS:
            raise ValueError(f"Unsupported document format: {file_format}")
        safe_file_name = PurePosixPath(file_name.replace("\\", "/")).name
        if not safe_file_name:
            raise ValueError("MinerU source file name must not be blank")

        if self._client is not None:
            return await self._parse_with_client(
                self._client,
                safe_file_name,
                stream,
            )
        async with httpx.AsyncClient() as client:
            return await self._parse_with_client(client, safe_file_name, stream)

    async def parse_pdf(
        self,
        file_name: str,
        stream: BinaryIO,
    ) -> MinerUParseResult:
        """保留 PDF 便捷入口，实际复用官方批量上传单文件流程。"""
        return await self.parse_document(file_name, stream, DocumentFormat.PDF)

    async def _parse_with_client(
        self,
        client: httpx.AsyncClient,
        file_name: str,
        stream: BinaryIO,
    ) -> MinerUParseResult:
        batch_id, upload_url, data_id = await self._request_upload_url(
            client,
            file_name,
        )
        await self._upload_document(client, upload_url, stream)
        result_url = await self._wait_for_result(
            client,
            batch_id=batch_id,
            data_id=data_id,
            file_name=file_name,
        )
        result_bytes = await self._download_result(client, result_url)
        return self._read_required_json(
            result_bytes,
            model_version=self._model_version,
            max_result_bytes=self._max_result_bytes,
        )

    async def _request_upload_url(
        self,
        client: httpx.AsyncClient,
        file_name: str,
    ) -> tuple[str, str, str]:
        data_id = uuid4().hex
        response = await client.post(
            f"{self._base_url}{MINERU_FILE_URLS_PATH}",
            headers=self._api_headers(),
            json={
                "files": [
                    {
                        "name": file_name,
                        "data_id": data_id,
                        "is_ocr": self._is_ocr,
                    }
                ],
                "model_version": self._model_version,
                "language": self._language,
                "enable_formula": self._enable_formula,
                "enable_table": self._enable_table,
            },
            timeout=self._request_timeout,
        )
        data = self._response_data(response)
        batch_id = data.get("batch_id")
        file_urls = data.get("file_urls")
        if not isinstance(batch_id, str) or not batch_id.strip():
            raise ValueError("MinerU upload response does not contain batch_id")
        if (
            not isinstance(file_urls, list)
            or len(file_urls) != 1
            or not isinstance(file_urls[0], str)
        ):
            raise ValueError("MinerU upload response must contain one file URL")
        upload_url = self._validate_external_https_url(file_urls[0], "upload")
        return batch_id, upload_url, data_id

    async def _upload_document(
        self,
        client: httpx.AsyncClient,
        upload_url: str,
        stream: BinaryIO,
    ) -> None:
        for attempt in range(self._max_retries + 1):
            stream.seek(0)
            try:
                response = await client.put(
                    upload_url,
                    content=_AsyncBinaryStream(stream),
                    timeout=self._upload_timeout,
                )
            except httpx.TransportError:
                if attempt >= self._max_retries:
                    raise RuntimeError(
                        "MinerU signed upload transport failed"
                    ) from None
                await self._sleep_before_retry(attempt)
                continue
            if self._should_retry(response.status_code, attempt):
                await self._sleep_before_retry(attempt)
                continue
            if response.is_error or response.is_redirect:
                raise RuntimeError(
                    "MinerU signed upload failed with HTTP status "
                    f"{response.status_code}"
                )
            return
        raise RuntimeError("MinerU upload exhausted configured retries")

    async def _wait_for_result(
        self,
        client: httpx.AsyncClient,
        *,
        batch_id: str,
        data_id: str,
        file_name: str,
    ) -> str:
        deadline = time.monotonic() + self._task_timeout_seconds
        while time.monotonic() <= deadline:
            response = await self._request_with_retry(
                client,
                "GET",
                f"{self._base_url}{MINERU_BATCH_RESULTS_PATH}/{batch_id}",
                headers=self._api_headers(),
            )
            data = self._response_data(response)
            result = self._select_extract_result(data, data_id, file_name)
            state = result.get("state")
            normalized_state = str(state or "").casefold()
            if normalized_state == MINERU_COMPLETED_STATUS:
                result_url = result.get("full_zip_url")
                if not isinstance(result_url, str):
                    raise ValueError("Completed MinerU task does not contain result URL")
                return self._validate_external_https_url(result_url, "result")
            if normalized_state == MINERU_FAILED_STATUS:
                raise RuntimeError("MinerU official task failed")
            if normalized_state not in MINERU_PENDING_STATUSES:
                raise ValueError("MinerU task returned an unsupported state")
            await asyncio.sleep(self._poll_interval_seconds)
        raise TimeoutError("MinerU task exceeded configured total timeout")

    async def _download_result(
        self,
        client: httpx.AsyncClient,
        result_url: str,
    ) -> bytes:
        for attempt in range(self._max_retries + 1):
            try:
                should_retry = False
                async with client.stream(
                    "GET",
                    result_url,
                    timeout=self._request_timeout,
                ) as response:
                    if self._should_retry(response.status_code, attempt):
                        should_retry = True
                    else:
                        if response.is_error or response.is_redirect:
                            raise RuntimeError(
                                "MinerU result download failed with HTTP status "
                                f"{response.status_code}"
                            )
                        content = bytearray()
                        async for chunk in response.aiter_bytes(
                            DEFAULT_DOWNLOAD_CHUNK_SIZE_BYTES
                        ):
                            content.extend(chunk)
                            if len(content) > self._max_result_bytes:
                                raise ValueError(
                                    "MinerU result exceeds configured size limit"
                                )
                        return bytes(content)
            except httpx.TransportError:
                if attempt >= self._max_retries:
                    raise RuntimeError(
                        "MinerU result download transport failed"
                    ) from None
                await self._sleep_before_retry(attempt)
                continue
            if should_retry:
                await self._sleep_before_retry(attempt)
        raise RuntimeError("MinerU result download exhausted configured retries")

    async def _request_with_retry(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        **kwargs: object,
    ) -> httpx.Response:
        for attempt in range(self._max_retries + 1):
            try:
                response = await client.request(
                    method,
                    url,
                    timeout=self._request_timeout,
                    **kwargs,
                )
            except httpx.TransportError:
                if attempt >= self._max_retries:
                    raise
                await self._sleep_before_retry(attempt)
                continue
            if self._should_retry(response.status_code, attempt):
                await self._sleep_before_retry(attempt)
                continue
            return response
        raise RuntimeError("MinerU request exhausted configured retries")

    def _should_retry(self, status_code: int, attempt: int) -> bool:
        return (
            status_code in MINERU_RETRYABLE_HTTP_STATUSES
            and attempt < self._max_retries
        )

    async def _sleep_before_retry(self, attempt: int) -> None:
        delay_seconds = self._retry_backoff_seconds * (2**attempt)
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)

    def _api_headers(self) -> dict[str, str]:
        return {
            "Authorization": self._authorization_header,
            "Accept": "application/json",
        }

    @staticmethod
    def _response_data(response: httpx.Response) -> dict[str, Any]:
        response.raise_for_status()
        try:
            body = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("MinerU API response is not valid JSON") from error
        if not isinstance(body, dict):
            raise ValueError("MinerU API response root must be an object")
        code = body.get("code")
        if code != MINERU_API_SUCCESS_CODE:
            # 只暴露稳定业务码；远程 msg 可能包含文件名、密钥或原文片段。
            raise RuntimeError(f"MinerU API returned business code {code!s}")
        data = body.get("data")
        if not isinstance(data, dict):
            raise ValueError("MinerU API response does not contain data object")
        return data

    @staticmethod
    def _select_extract_result(
        data: dict[str, Any],
        data_id: str,
        file_name: str,
    ) -> dict[str, Any]:
        results = data.get("extract_result")
        if not isinstance(results, list) or not all(
            isinstance(result, dict) for result in results
        ):
            raise ValueError("MinerU batch response does not contain result list")
        matches = [result for result in results if result.get("data_id") == data_id]
        if not matches:
            matches = [
                result
                for result in results
                if result.get("data_id") is None
                and result.get("file_name") == file_name
            ]
        if len(matches) != 1:
            raise ValueError("MinerU batch response does not uniquely match source file")
        return matches[0]

    @staticmethod
    def _validate_external_https_url(value: str, purpose: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme.casefold() != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError(f"MinerU {purpose} URL must be an HTTPS URL")
        return value

    @staticmethod
    def _read_required_json(
        content: bytes,
        *,
        model_version: str,
        max_result_bytes: int,
    ) -> MinerUParseResult:
        if len(content) > max_result_bytes:
            raise ValueError("MinerU result exceeds configured size limit")
        if not zipfile.is_zipfile(io.BytesIO(content)):
            raise ValueError("MinerU result is not a valid ZIP archive")
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            middle_infos = [
                info
                for info in archive.infolist()
                if info.filename.endswith(MINERU_MIDDLE_JSON_SUFFIX)
                or PurePosixPath(info.filename).name == MINERU_LAYOUT_JSON_FILE_NAME
            ]
            content_list_infos = [
                info
                for info in archive.infolist()
                if (
                    info.filename.endswith(MINERU_CONTENT_LIST_SUFFIX)
                    or PurePosixPath(info.filename).name
                    == MINERU_CONTENT_LIST_FILE_NAME
                )
                and not info.filename.endswith("_content_list_v2.json")
            ]
            if len(middle_infos) != 1:
                raise ValueError("MinerU result must contain exactly one middle JSON")
            if len(content_list_infos) != 1:
                raise ValueError(
                    "MinerU result must contain exactly one content list JSON"
                )
            required_infos = (middle_infos[0], content_list_infos[0])
            if any(info.file_size > max_result_bytes for info in required_infos):
                raise ValueError("MinerU JSON artifact exceeds configured size limit")
            middle_json = json.loads(archive.read(middle_infos[0]))
            content_list = json.loads(archive.read(content_list_infos[0]))
        if not isinstance(middle_json, dict):
            raise ValueError("MinerU middle JSON root must be an object")
        if not isinstance(content_list, list) or not all(
            isinstance(item, dict) for item in content_list
        ):
            raise ValueError("MinerU content list root must be an array of objects")
        return MinerUParseResult(
            middle_json=middle_json,
            content_list=content_list,
            parser_version=MINERU_OFFICIAL_API_PARSER_VERSION,
            parser_backend=model_version,
        )

    @staticmethod
    def read_required_json_for_test(
        content: bytes,
        *,
        model_version: str,
        max_result_bytes: int,
    ) -> MinerUParseResult:
        """仅暴露纯 ZIP 契约检查，便于无网络单元测试覆盖恶意归档边界。"""
        return MinerUApiClient._read_required_json(
            content,
            model_version=model_version,
            max_result_bytes=max_result_bytes,
        )
