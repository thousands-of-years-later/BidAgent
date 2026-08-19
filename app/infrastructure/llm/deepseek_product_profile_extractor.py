from __future__ import annotations

import asyncio
import json
from http import HTTPStatus

import httpx
from pydantic import SecretStr, ValidationError

from app.agents.product_profile_output_schemas import ProductProfileExtractionOutput
from app.agents.product_profile_prompts import (
    PRODUCT_PROFILE_EXTRACTION_SYSTEM_PROMPT,
    build_product_profile_extraction_user_prompt,
)
from app.domain.product_profile import ProductProfileAspect, ProductSemanticCandidate
from app.shared.constants import (
    DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
    DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
    DEFAULT_DEEPSEEK_MAX_RETRIES,
    DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
    DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
)


PROFILE_LLM_RETRYABLE_STATUS_CODES = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)
PROFILE_LLM_BACKOFF_BASE = 2


class DeepSeekProductProfileExtractor:
    """使用 DeepSeek JSON Output 从受限 top5 原文证据提取画像。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        model: str,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_DEEPSEEK_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
        max_output_tokens: int = DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
        max_input_characters: int = DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
    ) -> None:
        normalized_base = base_url.strip().rstrip("/")
        normalized_model = model.strip()
        if not normalized_base or not normalized_model:
            raise ValueError("DeepSeek profile endpoint and model must not be blank")
        if (
            timeout_seconds <= 0
            or max_retries < 0
            or retry_backoff_seconds < 0
            or max_output_tokens <= 0
            or max_input_characters <= 0
        ):
            raise ValueError("DeepSeek profile retry or token configuration is invalid")
        self._endpoint = f"{normalized_base}/chat/completions"
        self._api_key = api_key
        self._model = normalized_model
        self._client = client
        self._timeout = httpx.Timeout(timeout_seconds)
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_output_tokens = max_output_tokens
        self._max_input_characters = max_input_characters

    @property
    def model_name(self) -> str:
        return self._model

    async def extract(
        self,
        *,
        product_name: str,
        product_model: str | None,
        aspect: ProductProfileAspect,
        query: str,
        candidates: tuple[ProductSemanticCandidate, ...],
    ) -> ProductProfileExtractionOutput:
        if not candidates or len(candidates) > 5:
            raise ValueError("profile extraction candidates must contain one to five items")
        documents = [
            {
                "document_id": item.document_id,
                "content": item.semantic_text,
            }
            for item in candidates
        ]
        user_prompt = build_product_profile_extraction_user_prompt(
            product_name=product_name,
            product_model=product_model,
            aspect=aspect,
            query=query,
            documents=documents,
        )[: self._max_input_characters]
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": PRODUCT_PROFILE_EXTRACTION_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "max_tokens": self._max_output_tokens,
        }
        output = await self._request(payload)
        allowed_ids = {item.document_id for item in candidates}
        if any(item not in allowed_ids for item in output.evidence_document_ids):
            raise ValueError("LLM returned evidence outside rerank top five")
        return output

    async def _request(
        self,
        payload: dict[str, object],
    ) -> ProductProfileExtractionOutput:
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._post(payload)
                if response.status_code in PROFILE_LLM_RETRYABLE_STATUS_CODES:
                    last_error = httpx.HTTPStatusError(
                        "retryable DeepSeek profile response",
                        request=response.request,
                        response=response,
                    )
                else:
                    response.raise_for_status()
                    try:
                        return self._parse_response(response)
                    except ValueError as error:
                        last_error = error
            except httpx.TransportError as error:
                last_error = error
            if attempt < self._max_retries:
                await asyncio.sleep(
                    self._retry_backoff_seconds * (PROFILE_LLM_BACKOFF_BASE**attempt)
                )
        if last_error is None:
            raise RuntimeError("DeepSeek profile request failed without an error")
        raise last_error

    @staticmethod
    def _parse_response(response: httpx.Response) -> ProductProfileExtractionOutput:
        try:
            body = response.json()
            choice = body["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ValueError("DeepSeek profile JSON output was truncated")
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("DeepSeek profile JSON output is blank")
            return ProductProfileExtractionOutput.model_validate(json.loads(content))
        except (KeyError, IndexError, TypeError, json.JSONDecodeError, ValidationError) as error:
            raise ValueError("DeepSeek profile response contract is invalid") from error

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
