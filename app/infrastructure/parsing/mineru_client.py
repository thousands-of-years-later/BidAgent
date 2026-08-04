from __future__ import annotations

import asyncio
import io
import json
import time
import zipfile
from dataclasses import dataclass
from typing import Any, BinaryIO

import httpx

from app.domain.ori_document import DocumentFormat
from app.shared.constants import (
    DEFAULT_MINERU_BACKEND,
    DEFAULT_MINERU_MAX_RESULT_BYTES,
    DOCX_MEDIA_TYPE,
    PDF_MEDIA_TYPE,
)


MINERU_TASKS_PATH = "/tasks"
MINERU_COMPLETED_STATUSES = frozenset({"completed", "succeeded", "success"})
MINERU_FAILED_STATUSES = frozenset({"failed", "error", "cancelled", "canceled"})
MINERU_CONTENT_LIST_SUFFIX = "_content_list.json"
MINERU_MIDDLE_JSON_SUFFIX = "_middle.json"


@dataclass(frozen=True, slots=True)
class MinerUParseResult:
    """MinerU 任务 ZIP 中业务需要的两个原始 JSON。"""

    middle_json: dict[str, Any]
    content_list: list[dict[str, Any]]


class MinerUApiClient:
    """MinerU 3.4.4 异步任务接口的受限 HTTP 客户端。"""

    def __init__(
        self,
        *,
        base_url: str,
        client: httpx.AsyncClient | None = None,
        backend: str = DEFAULT_MINERU_BACKEND,
        connect_timeout_seconds: float = 5.0,
        read_timeout_seconds: float = 60.0,
        poll_interval_seconds: float = 2.0,
        task_timeout_seconds: float = 900.0,
        max_result_bytes: int = DEFAULT_MINERU_MAX_RESULT_BYTES,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._backend = backend
        self._timeout = httpx.Timeout(
            connect=connect_timeout_seconds,
            read=read_timeout_seconds,
            write=read_timeout_seconds,
            pool=connect_timeout_seconds,
        )
        self._poll_interval_seconds = poll_interval_seconds
        self._task_timeout_seconds = task_timeout_seconds
        self._max_result_bytes = max_result_bytes

    async def parse_document(
        self,
        file_name: str,
        stream: BinaryIO,
        file_format: DocumentFormat,
    ) -> MinerUParseResult:
        """提交受支持的源文档，等待完成并验证 ZIP 内的 JSON 产物。"""
        task_id = await self._submit(file_name, stream, file_format)
        await self._wait_for_completion(task_id)
        result_bytes = await self._download_result(task_id)
        return self._read_required_json(result_bytes)

    async def parse_pdf(
        self,
        file_name: str,
        stream: BinaryIO,
    ) -> MinerUParseResult:
        """兼容既有 PDF 调用方；新代码应使用 parse_document。"""
        return await self.parse_document(file_name, stream, DocumentFormat.PDF)

    async def _submit(
        self,
        file_name: str,
        stream: BinaryIO,
        file_format: DocumentFormat,
    ) -> str:
        stream.seek(0)
        response = await self._request(
            "POST",
            MINERU_TASKS_PATH,
            files={
                "files": (
                    file_name,
                    stream,
                    self._media_type_for_format(file_format),
                )
            },
            data={
                "backend": self._backend,
                "return_md": "false",
                "return_middle_json": "true",
                "return_content_list": "true",
                "return_images": "false",
                "response_format_zip": "true",
                "return_original_file": "false",
            },
        )
        response.raise_for_status()
        body = response.json()
        task_id = body.get("task_id") if isinstance(body, dict) else None
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("MinerU task response does not contain task_id")
        return task_id

    @staticmethod
    def _media_type_for_format(file_format: DocumentFormat) -> str:
        if file_format is DocumentFormat.PDF:
            return PDF_MEDIA_TYPE
        if file_format is DocumentFormat.DOCX:
            return DOCX_MEDIA_TYPE
        raise ValueError(f"Unsupported document format: {file_format}")

    async def _wait_for_completion(self, task_id: str) -> None:
        deadline = time.monotonic() + self._task_timeout_seconds
        while time.monotonic() <= deadline:
            response = await self._request("GET", f"{MINERU_TASKS_PATH}/{task_id}")
            response.raise_for_status()
            body = response.json()
            status = body.get("status") if isinstance(body, dict) else None
            normalized_status = str(status or "").casefold()
            if normalized_status in MINERU_COMPLETED_STATUSES:
                return
            if normalized_status in MINERU_FAILED_STATUSES:
                raise RuntimeError(f"MinerU task failed with status {normalized_status}")
            await asyncio.sleep(self._poll_interval_seconds)
        raise TimeoutError("MinerU task exceeded configured total timeout")

    async def _download_result(self, task_id: str) -> bytes:
        response = await self._request(
            "GET", f"{MINERU_TASKS_PATH}/{task_id}/result"
        )
        response.raise_for_status()
        content = response.content
        if len(content) > self._max_result_bytes:
            raise ValueError("MinerU result exceeds configured size limit")
        if not zipfile.is_zipfile(io.BytesIO(content)):
            raise ValueError("MinerU result is not a valid ZIP archive")
        return content

    @staticmethod
    def _read_required_json(content: bytes) -> MinerUParseResult:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            middle_names = [
                name for name in names if name.endswith(MINERU_MIDDLE_JSON_SUFFIX)
            ]
            content_list_names = [
                name
                for name in names
                if name.endswith(MINERU_CONTENT_LIST_SUFFIX)
                and not name.endswith("_content_list_v2.json")
            ]
            if len(middle_names) != 1:
                raise ValueError("MinerU result must contain exactly one middle JSON")
            if len(content_list_names) != 1:
                raise ValueError("MinerU result must contain exactly one content list JSON")
            middle_json = json.loads(archive.read(middle_names[0]))
            content_list = json.loads(archive.read(content_list_names[0]))
        if not isinstance(middle_json, dict):
            raise ValueError("MinerU middle JSON root must be an object")
        if not isinstance(content_list, list) or not all(
            isinstance(item, dict) for item in content_list
        ):
            raise ValueError("MinerU content list root must be an array of objects")
        return MinerUParseResult(
            middle_json=middle_json,
            content_list=content_list,
        )

    async def _request(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        url = f"{self._base_url}{path}"
        if self._client is not None:
            return await self._client.request(
                method, url, timeout=self._timeout, **kwargs
            )
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            return await client.request(method, url, **kwargs)
