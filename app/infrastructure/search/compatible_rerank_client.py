from __future__ import annotations

import asyncio
from http import HTTPStatus

import httpx
from pydantic import SecretStr, ValidationError

from app.domain.product_profile import RerankResult


RERANK_RETRYABLE_STATUS_CODES = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)
RERANK_BACKOFF_BASE = 2


class CompatibleRerankClient:
    """调用 query/documents `/reranks` 契约并严格校验归一化结果。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        model: str,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.5,
    ) -> None:
        normalized_base = base_url.strip().rstrip("/")
        normalized_model = model.strip()
        if not normalized_base or not normalized_model:
            raise ValueError("rerank base URL and model must not be blank")
        if timeout_seconds <= 0 or max_retries < 0 or retry_backoff_seconds < 0:
            raise ValueError("rerank retry configuration is invalid")
        self._endpoint = f"{normalized_base}/reranks"
        self._api_key = api_key
        self._model = normalized_model
        self._client = client
        self._timeout = httpx.Timeout(timeout_seconds)
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds

    @property
    def model_name(self) -> str:
        return self._model

    async def rerank(
        self,
        *,
        query: str,
        documents: tuple[str, ...],
        top_n: int,
    ) -> tuple[RerankResult, ...]:
        normalized_query = query.strip()
        if not normalized_query or not documents:
            raise ValueError("rerank query and documents must not be empty")
        if any(not document.strip() for document in documents):
            raise ValueError("rerank document must not be blank")
        if not 1 <= top_n <= len(documents):
            raise ValueError("rerank top_n is outside document range")
        payload = {
            "model": self._model,
            "query": normalized_query,
            "documents": list(documents),
            "top_n": top_n,
            "return_documents": False,
        }
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._post(payload)
                if response.status_code in RERANK_RETRYABLE_STATUS_CODES:
                    last_error = httpx.HTTPStatusError(
                        "retryable rerank response",
                        request=response.request,
                        response=response,
                    )
                else:
                    response.raise_for_status()
                    return self._parse_response(response, len(documents), top_n)
            except httpx.TransportError as error:
                last_error = error
            if attempt < self._max_retries:
                await asyncio.sleep(
                    self._retry_backoff_seconds * (RERANK_BACKOFF_BASE**attempt)
                )
        if last_error is None:
            raise RuntimeError("rerank request failed without an error")
        raise last_error

    @staticmethod
    def _parse_response(
        response: httpx.Response,
        document_count: int,
        top_n: int,
    ) -> tuple[RerankResult, ...]:
        try:
            payload = response.json()
            raw_results = payload["results"]
            results = tuple(
                RerankResult(index=item["index"], score=item["relevance_score"])
                for item in raw_results
            )
        except (KeyError, TypeError, ValueError, ValidationError) as error:
            raise ValueError("rerank response contract is invalid") from error
        indices = tuple(item.index for item in results)
        if len(results) != top_n:
            raise ValueError("rerank result count does not match top_n")
        if len(set(indices)) != len(indices):
            raise ValueError("rerank result indices must be distinct")
        if any(index >= document_count for index in indices):
            raise ValueError("rerank result index is outside document range")
        if tuple(item.score for item in results) != tuple(
            sorted((item.score for item in results), reverse=True)
        ):
            raise ValueError("rerank results must be ordered by descending score")
        return results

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
