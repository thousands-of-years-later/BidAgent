from __future__ import annotations

import json
from http import HTTPStatus

import httpx
import pytest
from pydantic import SecretStr

from app.infrastructure.llm.aliyun_embedding_client import (
    AliyunEmbeddingClient,
    build_aliyun_embedding_client,
)
from app.shared.config import Settings
from app.shared.exceptions import EmbeddingResponseError


BASE_URL = "https://workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
MODEL = "text-embedding-v4"
DIMENSION = 1024
BASE_SETTINGS = {
    "DATABASE_URL": "postgresql+asyncpg://user:password@localhost/bid_agent",
    "MINIO_ENDPOINT": "localhost:9000",
    "MINIO_ACCESS_KEY": "test-access-key",
    "MINIO_SECRET_KEY": "test-secret-key",
}


def _response(vectors: list[list[float]], indices: list[int] | None = None) -> httpx.Response:
    response_indices = indices or list(range(len(vectors)))
    return httpx.Response(
        HTTPStatus.OK,
        json={
            "object": "list",
            "model": MODEL,
            "data": [
                {"object": "embedding", "index": index, "embedding": vector}
                for index, vector in zip(response_indices, vectors, strict=True)
            ],
        },
    )


def test_build_client_requires_remote_configuration() -> None:
    # 单元测试不能读取开发机已经配置的远程地址和密钥。
    settings = Settings(_env_file=None, **BASE_SETTINGS)

    with pytest.raises(ValueError, match="not configured"):
        build_aliyun_embedding_client(settings)


@pytest.mark.asyncio
async def test_embed_texts_sends_openai_compatible_request_and_restores_order() -> None:
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers["Authorization"]
        captured["payload"] = json.loads(request.content)
        return _response(
            [[2.0] * DIMENSION, [1.0] * DIMENSION],
            indices=[1, 0],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
        client = AliyunEmbeddingClient(
            base_url=BASE_URL,
            api_key=SecretStr("test-secret"),
            model=MODEL,
            dimension=DIMENSION,
            client=http_client,
            max_retries=0,
        )
        result = await client.embed_texts(("第一段", "第二段"))

    assert result[0][0] == 1.0
    assert result[1][0] == 2.0
    assert captured == {
        "url": f"{BASE_URL}/embeddings",
        "authorization": "Bearer test-secret",
        "payload": {
            "model": MODEL,
            "input": ["第一段", "第二段"],
            "dimensions": DIMENSION,
            "encoding_format": "float",
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "texts",
    [(), (" ",), tuple(str(index) for index in range(11))],
)
async def test_embed_texts_rejects_invalid_batches(texts: tuple[str, ...]) -> None:
    client = AliyunEmbeddingClient(
        base_url=BASE_URL,
        api_key=SecretStr("test-secret"),
        model=MODEL,
        dimension=DIMENSION,
    )

    with pytest.raises(ValueError):
        await client.embed_texts(texts)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(HTTPStatus.OK, content=b"not-json"),
        _response([[1.0] * DIMENSION]),
        _response([[1.0] * (DIMENSION - 1), [2.0] * DIMENSION]),
        _response([[1.0] * DIMENSION, [2.0] * DIMENSION], indices=[0, 0]),
    ],
)
async def test_embed_texts_rejects_invalid_response_contract(
    response: httpx.Response,
) -> None:
    async def respond(_: httpx.Request) -> httpx.Response:
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
        client = AliyunEmbeddingClient(
            base_url=BASE_URL,
            api_key=SecretStr("test-secret"),
            model=MODEL,
            dimension=DIMENSION,
            client=http_client,
            max_retries=0,
        )
        with pytest.raises(EmbeddingResponseError):
            await client.embed_texts(("第一段", "第二段"))


@pytest.mark.asyncio
async def test_embed_texts_retries_retryable_status_then_succeeds() -> None:
    call_count = 0

    async def respond(_: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return httpx.Response(HTTPStatus.TOO_MANY_REQUESTS)
        return _response([[1.0] * DIMENSION])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
        client = AliyunEmbeddingClient(
            base_url=BASE_URL,
            api_key=SecretStr("test-secret"),
            model=MODEL,
            dimension=DIMENSION,
            client=http_client,
            max_retries=1,
            retry_backoff_seconds=0,
        )
        result = await client.embed_texts(("文本",))

    assert len(result[0]) == DIMENSION
    assert call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status_code",
    [HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN, HTTPStatus.BAD_REQUEST],
)
async def test_embed_texts_does_not_retry_non_retryable_status(
    status_code: HTTPStatus,
) -> None:
    call_count = 0

    async def respond(_: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(status_code)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
        client = AliyunEmbeddingClient(
            base_url=BASE_URL,
            api_key=SecretStr("test-secret"),
            model=MODEL,
            dimension=DIMENSION,
            client=http_client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(httpx.HTTPStatusError):
            await client.embed_texts(("文本",))

    assert call_count == 1


@pytest.mark.asyncio
async def test_embed_texts_raises_after_transport_retries_are_exhausted() -> None:
    call_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        raise httpx.ReadTimeout("timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http_client:
        client = AliyunEmbeddingClient(
            base_url=BASE_URL,
            api_key=SecretStr("test-secret"),
            model=MODEL,
            dimension=DIMENSION,
            client=http_client,
            max_retries=1,
            retry_backoff_seconds=0,
        )
        with pytest.raises(httpx.ReadTimeout):
            await client.embed_texts(("文本",))

    assert call_count == 2
