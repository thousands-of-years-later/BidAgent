from __future__ import annotations

import io
import json
import zipfile

import httpx
import pytest
from pydantic import SecretStr

from app.infrastructure.parsing.mineru_client import MinerUApiClient


API_BASE_URL = "https://mineru.net/api/v4"
API_TOKEN = "private-mineru-token"
UPLOAD_URL = "https://mineru-upload.example/signed-object"
RESULT_URL = "https://cdn-mineru.example/result.zip"


def _result_zip(
    *,
    middle_name: str = "layout.json",
    include_middle: bool = True,
    include_content_list: bool = True,
) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, mode="w") as archive:
        if include_middle:
            archive.writestr(
                f"sample/{middle_name}",
                json.dumps(
                    {"pdf_info": [{"page_idx": 0, "para_blocks": []}]}
                ),
            )
        if include_content_list:
            archive.writestr("sample/sample_content_list.json", "[]")
    return target.getvalue()


@pytest.mark.asyncio
async def test_official_batch_upload_is_polled_and_zip_is_validated() -> None:
    requests: list[httpx.Request] = []
    uploaded = b""
    data_id = ""
    poll_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal uploaded, data_id, poll_count
        requests.append(request)
        if request.method == "POST" and request.url.path == "/api/v4/file-urls/batch":
            assert request.headers["authorization"] == f"Bearer {API_TOKEN}"
            payload = json.loads((await request.aread()).decode("utf-8"))
            assert payload["model_version"] == "pipeline"
            assert payload["language"] == "ch"
            assert payload["enable_formula"] is True
            assert payload["enable_table"] is True
            assert payload["files"][0]["name"] == "sample.pdf"
            assert payload["files"][0]["is_ocr"] is False
            data_id = payload["files"][0]["data_id"]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"batch_id": "batch-1", "file_urls": [UPLOAD_URL]},
                    "msg": "ok",
                },
            )
        if request.method == "PUT" and str(request.url) == UPLOAD_URL:
            assert "authorization" not in request.headers
            assert "content-type" not in request.headers
            uploaded = await request.aread()
            return httpx.Response(200)
        if request.method == "GET" and request.url.path.endswith(
            "/extract-results/batch/batch-1"
        ):
            assert request.headers["authorization"] == f"Bearer {API_TOKEN}"
            poll_count += 1
            state = "running" if poll_count == 1 else "done"
            result: dict[str, object] = {
                "file_name": "sample.pdf",
                "data_id": data_id,
                "state": state,
                "err_msg": "",
            }
            if state == "done":
                result["full_zip_url"] = RESULT_URL
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"batch_id": "batch-1", "extract_result": [result]},
                    "msg": "ok",
                },
            )
        if request.method == "GET" and str(request.url) == RESULT_URL:
            assert "authorization" not in request.headers
            return httpx.Response(200, content=_result_zip())
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        mineru = MinerUApiClient(
            base_url=API_BASE_URL,
            api_token=SecretStr(API_TOKEN),
            client=client,
            poll_interval_seconds=0,
            task_timeout_seconds=5,
            retry_backoff_seconds=0,
        )
        result = await mineru.parse_pdf("sample.pdf", io.BytesIO(b"%PDF-test"))

    assert uploaded == b"%PDF-test"
    assert result.middle_json["pdf_info"][0]["page_idx"] == 0
    assert result.content_list == []
    assert result.parser_version == "official-api-v4"
    assert result.parser_backend == "pipeline"
    assert poll_count == 2
    assert [request.method for request in requests] == [
        "POST",
        "PUT",
        "GET",
        "GET",
        "GET",
    ]


def test_legacy_middle_json_name_remains_accepted() -> None:
    result = MinerUApiClient.read_required_json_for_test(
        _result_zip(middle_name="sample_middle.json"),
        model_version="pipeline",
        max_result_bytes=1024 * 1024,
    )

    assert result.parser_version == "official-api-v4"
    assert result.parser_backend == "pipeline"


@pytest.mark.asyncio
async def test_same_signed_upload_is_retried_after_transport_timeout() -> None:
    data_id = ""
    upload_attempts = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal data_id, upload_attempts
        if request.method == "POST":
            payload = json.loads((await request.aread()).decode("utf-8"))
            data_id = payload["files"][0]["data_id"]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"batch_id": "batch-1", "file_urls": [UPLOAD_URL]},
                },
            )
        if request.method == "PUT":
            upload_attempts += 1
            await request.aread()
            if upload_attempts == 1:
                raise httpx.ReadTimeout("simulated timeout", request=request)
            return httpx.Response(200)
        if request.url.path.endswith("/extract-results/batch/batch-1"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "batch_id": "batch-1",
                        "extract_result": [
                            {
                                "file_name": "sample.pdf",
                                "data_id": data_id,
                                "state": "done",
                                "full_zip_url": RESULT_URL,
                            }
                        ],
                    },
                },
            )
        if str(request.url) == RESULT_URL:
            return httpx.Response(200, content=_result_zip())
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        mineru = MinerUApiClient(
            base_url=API_BASE_URL,
            api_token=SecretStr(API_TOKEN),
            client=client,
            poll_interval_seconds=0,
            max_retries=1,
            retry_backoff_seconds=0,
        )
        result = await mineru.parse_pdf("sample.pdf", io.BytesIO(b"%PDF-test"))

    assert result.parser_version == "official-api-v4"
    assert upload_attempts == 2


@pytest.mark.asyncio
async def test_api_business_error_does_not_expose_token_or_remote_message() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": "A0202", "msg": f"bad token {API_TOKEN}", "data": {}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        mineru = MinerUApiClient(
            base_url=API_BASE_URL,
            api_token=SecretStr(API_TOKEN),
            client=client,
            retry_backoff_seconds=0,
        )
        with pytest.raises(RuntimeError, match="A0202") as error:
            await mineru.parse_pdf("sample.pdf", io.BytesIO(b"%PDF-test"))

    assert API_TOKEN not in str(error.value)


@pytest.mark.asyncio
async def test_failed_task_is_not_reported_as_unknown() -> None:
    data_id = ""

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal data_id
        if request.method == "POST":
            payload = json.loads((await request.aread()).decode("utf-8"))
            data_id = payload["files"][0]["data_id"]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"batch_id": "batch-1", "file_urls": [UPLOAD_URL]},
                },
            )
        if request.method == "PUT":
            return httpx.Response(200)
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "batch_id": "batch-1",
                    "extract_result": [
                        {
                            "file_name": "sample.pdf",
                            "data_id": data_id,
                            "state": "failed",
                            "err_msg": "OCR failed with source text",
                        }
                    ],
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        mineru = MinerUApiClient(
            base_url=API_BASE_URL,
            api_token=SecretStr(API_TOKEN),
            client=client,
            poll_interval_seconds=0,
            retry_backoff_seconds=0,
        )
        with pytest.raises(RuntimeError, match="failed") as error:
            await mineru.parse_pdf("sample.pdf", io.BytesIO(b"%PDF-test"))

    assert "source text" not in str(error.value)


@pytest.mark.parametrize(
    "content",
    (
        b"not-a-zip",
        _result_zip(include_middle=False),
        _result_zip(include_content_list=False),
    ),
)
def test_invalid_or_incomplete_result_archive_is_rejected(content: bytes) -> None:
    with pytest.raises(ValueError):
        MinerUApiClient.read_required_json_for_test(
            content,
            model_version="pipeline",
            max_result_bytes=1024 * 1024,
        )


def test_result_size_limit_is_enforced_before_json_loading() -> None:
    content = _result_zip()

    with pytest.raises(ValueError, match="size"):
        MinerUApiClient.read_required_json_for_test(
            content,
            model_version="pipeline",
            max_result_bytes=len(content) - 1,
        )


def test_blank_token_is_rejected_without_echoing_secret() -> None:
    with pytest.raises(ValueError, match="token") as error:
        MinerUApiClient(
            base_url=API_BASE_URL,
            api_token=SecretStr("   "),
        )

    assert "SecretStr" not in str(error.value)
