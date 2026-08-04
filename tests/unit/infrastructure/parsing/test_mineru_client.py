from __future__ import annotations

import io
import json
import zipfile

import httpx
import pytest

from app.domain.ori_document import DocumentFormat
from app.infrastructure.parsing.mineru_client import MinerUApiClient


def _result_zip(*, include_middle: bool = True, backend: str = "pipeline") -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, mode="w") as archive:
        if include_middle:
            archive.writestr(
                "sample/auto/sample_middle.json",
                json.dumps(
                    {
                        "_backend": backend,
                        "_version_name": "3.4.4",
                        "pdf_info": [{"page_idx": 0, "para_blocks": []}],
                    }
                ),
            )
        archive.writestr("sample/auto/sample_content_list.json", "[]")
    return target.getvalue()


@pytest.mark.asyncio
async def test_async_task_is_polled_and_result_zip_is_validated() -> None:
    requests: list[httpx.Request] = []
    status_calls = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal status_calls
        requests.append(request)
        if request.method == "POST" and request.url.path == "/tasks":
            body = await request.aread()
            assert b'return_middle_json"\r\n\r\ntrue' in body
            assert b'return_content_list"\r\n\r\ntrue' in body
            assert b'response_format_zip"\r\n\r\ntrue' in body
            assert b'backend"\r\n\r\npipeline' in body
            return httpx.Response(202, json={"task_id": "task-1", "status": "pending"})
        if request.url.path == "/tasks/task-1":
            status_calls += 1
            return httpx.Response(
                200,
                json={"task_id": "task-1", "status": "completed"},
            )
        if request.url.path == "/tasks/task-1/result":
            return httpx.Response(
                200,
                content=_result_zip(),
                headers={"content-type": "application/zip"},
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        mineru = MinerUApiClient(
            base_url="http://mineru:8000",
            client=client,
            poll_interval_seconds=0,
            task_timeout_seconds=5,
        )
        result = await mineru.parse_pdf("sample.pdf", io.BytesIO(b"%PDF-test"))

    assert result.middle_json["_version_name"] == "3.4.4"
    assert result.content_list == []
    assert status_calls == 1
    assert [request.url.path for request in requests] == [
        "/tasks",
        "/tasks/task-1",
        "/tasks/task-1/result",
    ]


@pytest.mark.asyncio
async def test_docx_task_is_submitted_with_its_standard_media_type() -> None:
    requests: list[httpx.Request] = []

    async def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST" and request.url.path == "/tasks":
            body = await request.aread()
            assert b"sample.docx" in body
            assert (
                b"application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                in body
            )
            return httpx.Response(202, json={"task_id": "task-docx"})
        if request.url.path == "/tasks/task-docx":
            return httpx.Response(200, json={"status": "completed"})
        if request.url.path == "/tasks/task-docx/result":
            return httpx.Response(200, content=_result_zip(backend="office"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        mineru = MinerUApiClient(
            base_url="http://mineru:8000",
            client=client,
            poll_interval_seconds=0,
            task_timeout_seconds=5,
        )
        result = await mineru.parse_document(
            "sample.docx",
            io.BytesIO(b"PK\x03\x04docx-content"),
            DocumentFormat.DOCX,
        )

    assert result.middle_json["_backend"] == "office"
    assert [request.url.path for request in requests] == [
        "/tasks",
        "/tasks/task-docx",
        "/tasks/task-docx/result",
    ]


@pytest.mark.asyncio
async def test_missing_required_json_in_result_zip_is_rejected() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"task_id": "task-1"})
        if request.url.path.endswith("/result"):
            return httpx.Response(200, content=_result_zip(include_middle=False))
        return httpx.Response(200, json={"status": "completed"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        mineru = MinerUApiClient(
            base_url="http://mineru:8000",
            client=client,
            poll_interval_seconds=0,
            task_timeout_seconds=5,
        )
        with pytest.raises(ValueError, match="middle"):
            await mineru.parse_pdf("sample.pdf", io.BytesIO(b"%PDF-test"))


@pytest.mark.asyncio
async def test_failed_mineru_task_is_not_reported_as_unknown() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"task_id": "task-1"})
        return httpx.Response(
            200,
            json={"status": "failed", "error": "OCR model unavailable"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        mineru = MinerUApiClient(
            base_url="http://mineru:8000",
            client=client,
            poll_interval_seconds=0,
            task_timeout_seconds=5,
        )
        with pytest.raises(RuntimeError, match="failed"):
            await mineru.parse_pdf("sample.pdf", io.BytesIO(b"%PDF-test"))
