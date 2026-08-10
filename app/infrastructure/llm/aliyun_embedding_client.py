from __future__ import annotations

import asyncio
import json
import math
from http import HTTPStatus

import httpx
from pydantic import SecretStr

from app.shared.config import Settings
from app.shared.constants import (
    DEFAULT_EMBEDDING_BATCH_SIZE,
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MAX_RETRIES,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_EMBEDDING_RETRY_BACKOFF_SECONDS,
    DEFAULT_EMBEDDING_TIMEOUT_SECONDS,
    MAX_EMBEDDING_BATCH_SIZE,
)
from app.shared.exceptions import EmbeddingResponseError


EMBEDDINGS_ENDPOINT_PATH = "/embeddings"
RETRY_BACKOFF_EXPONENTIAL_BASE = 2
RETRYABLE_EMBEDDING_STATUS_CODES = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)


class AliyunEmbeddingClient:
    """调用阿里云百炼的 OpenAI 兼容 Embedding 接口。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        model: str = DEFAULT_EMBEDDING_MODEL,
        dimension: int = DEFAULT_EMBEDDING_DIMENSION,
        batch_size: int = DEFAULT_EMBEDDING_BATCH_SIZE,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = DEFAULT_EMBEDDING_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_EMBEDDING_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_EMBEDDING_RETRY_BACKOFF_SECONDS,
    ) -> None:
        if not base_url.strip():
            raise ValueError("embedding base URL must not be blank")
        if not model.strip():
            raise ValueError("embedding model must not be blank")
        if dimension <= 0:
            raise ValueError("embedding dimension must be positive")
        if not 1 <= batch_size <= MAX_EMBEDDING_BATCH_SIZE:
            raise ValueError(
                f"embedding batch size must be between 1 and {MAX_EMBEDDING_BATCH_SIZE}"
            )
        if timeout_seconds <= 0:
            raise ValueError("embedding timeout must be positive")
        if max_retries < 0 or retry_backoff_seconds < 0:
            raise ValueError("embedding retry settings must not be negative")

        self._endpoint = f"{base_url.rstrip('/')}{EMBEDDINGS_ENDPOINT_PATH}"
        self._api_key = api_key
        self._model = model
        self._dimension = dimension
        self._batch_size = batch_size
        self._client = client
        self._timeout = httpx.Timeout(timeout_seconds)
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds

    async def embed_texts(
        self,
        texts: tuple[str, ...],
    ) -> tuple[tuple[float, ...], ...]:
        """生成单批向量；非法输入在发起网络请求之前立即失败。"""
        if not texts:
            raise ValueError("embedding input must not be empty")
        if len(texts) > self._batch_size:
            raise ValueError("embedding input exceeds configured batch size")
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise ValueError("embedding input text must not be blank")

        payload: dict[str, object] = {
            "model": self._model,
            "input": list(texts),
            "dimensions": self._dimension,
            "encoding_format": "float",
        }
        response = await self._request_with_retry(payload)
        return self._parse_response(response, expected_count=len(texts))

    async def _request_with_retry(
        self,
        payload: dict[str, object],
    ) -> httpx.Response:
        """只重试传输错误、限流和明确可恢复的服务端错误。"""
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._post(payload)
                if response.status_code not in RETRYABLE_EMBEDDING_STATUS_CODES:
                    response.raise_for_status()
                    return response
                last_error = httpx.HTTPStatusError(
                    "retryable embedding response",
                    request=response.request,
                    response=response,
                )
            except httpx.TransportError as error:
                last_error = error

            if attempt < self._max_retries:
                backoff_seconds = self._retry_backoff_seconds * (
                    RETRY_BACKOFF_EXPONENTIAL_BASE**attempt
                )
                await asyncio.sleep(backoff_seconds)

        if last_error is None:
            raise RuntimeError("embedding request failed without an error")
        raise last_error

    async def _post(self, payload: dict[str, object]) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        if self._client is not None:
            return await self._client.post(
                self._endpoint,
                headers=headers,
                json=payload,
                timeout=self._timeout,
            )
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            return await client.post(self._endpoint, headers=headers, json=payload)

    def _parse_response(
        self,
        response: httpx.Response,
        *,
        expected_count: int,
    ) -> tuple[tuple[float, ...], ...]:
        """严格验证响应，不猜测缺失索引，也不接受非有限浮点数。"""
        try:
            body = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise EmbeddingResponseError(
                "embedding response body is not valid JSON"
            ) from error

        try:
            data = body["data"]
        except (KeyError, TypeError) as error:
            raise EmbeddingResponseError(
                "embedding response does not contain data"
            ) from error
        if not isinstance(data, list) or len(data) != expected_count:
            raise EmbeddingResponseError("embedding response count does not match input")

        vectors_by_index: dict[int, tuple[float, ...]] = {}
        for item in data:
            try:
                index = item["index"]
                raw_vector = item["embedding"]
            except (KeyError, TypeError) as error:
                raise EmbeddingResponseError(
                    "embedding response item is invalid"
                ) from error
            if not isinstance(index, int) or isinstance(index, bool):
                raise EmbeddingResponseError("embedding response index is invalid")
            if index in vectors_by_index or not 0 <= index < expected_count:
                raise EmbeddingResponseError("embedding response indices are invalid")
            if not isinstance(raw_vector, list) or len(raw_vector) != self._dimension:
                raise EmbeddingResponseError("embedding response dimension is invalid")

            vector: list[float] = []
            for value in raw_vector:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise EmbeddingResponseError(
                        "embedding response contains a non-numeric value"
                    )
                normalized_value = float(value)
                if not math.isfinite(normalized_value):
                    raise EmbeddingResponseError(
                        "embedding response contains a non-finite value"
                    )
                vector.append(normalized_value)
            vectors_by_index[index] = tuple(vector)

        if set(vectors_by_index) != set(range(expected_count)):
            raise EmbeddingResponseError("embedding response indices are incomplete")
        return tuple(vectors_by_index[index] for index in range(expected_count))


def build_aliyun_embedding_client(
    settings: Settings,
    *,
    client: httpx.AsyncClient | None = None,
) -> AliyunEmbeddingClient:
    """从统一运行时配置装配客户端，并在首次实际使用前检查私密配置。"""
    if settings.embedding_base_url is None or settings.embedding_api_key is None:
        raise ValueError("remote embedding service is not configured")
    return AliyunEmbeddingClient(
        base_url=str(settings.embedding_base_url),
        api_key=settings.embedding_api_key,
        model=settings.embedding_model,
        dimension=settings.embedding_dimension,
        batch_size=settings.embedding_batch_size,
        client=client,
        timeout_seconds=settings.embedding_timeout_seconds,
        max_retries=settings.embedding_max_retries,
        retry_backoff_seconds=settings.embedding_retry_backoff_seconds,
    )
