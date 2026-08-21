from __future__ import annotations

import asyncio
import json
from http import HTTPStatus

import httpx
from pydantic import SecretStr, ValidationError

from app.agents.bid_document_section_output_schemas import (
    UNKNOWN_SECTION_IDENTIFIER,
    BidDocumentSectionSelectionOutput,
)
from app.agents.bid_document_section_prompts import (
    BID_DOCUMENT_SECTION_SYSTEM_PROMPT,
    build_bid_document_section_user_prompt,
)
from app.domain.bid_document_section import TenderTopLevelSection
from app.shared.constants import (
    DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
    DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
    DEFAULT_DEEPSEEK_MAX_RETRIES,
    DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
    DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
)


RETRYABLE_SECTION_LLM_STATUS_CODES = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)
RETRY_BACKOFF_EXPONENTIAL_BASE = 2


class TenderSectionPromptTooLargeError(ValueError):
    """完整目录候选超过配置上限，禁止截断后产生不完整判断。"""


class DeepSeekBidDocumentSectionSelector:
    """通过 DeepSeek JSON Output 严格选择一个目录标识。"""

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
        self._endpoint = f"{base_url.rstrip('/')}/chat/completions"
        self._api_key = api_key
        self._model = model
        self._client = client
        self._timeout = httpx.Timeout(timeout_seconds)
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_output_tokens = max_output_tokens
        self._max_input_characters = max_input_characters

    @property
    def model_name(self) -> str:
        """返回写入分析审计快照的模型名称。"""
        return self._model

    async def select_section(
        self,
        sections: tuple[TenderTopLevelSection, ...],
    ) -> BidDocumentSectionSelectionOutput:
        if not sections:
            raise ValueError("section whitelist must not be empty")
        user_prompt = build_bid_document_section_user_prompt(sections)
        if len(user_prompt) > self._max_input_characters:
            raise TenderSectionPromptTooLargeError(
                "tender section prompt exceeds the configured input limit"
            )
        payload: dict[str, object] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": BID_DOCUMENT_SECTION_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "max_tokens": self._max_output_tokens,
        }
        output = await self._request_with_retry(payload)
        allowed_identifiers = {section.identifier for section in sections}
        if (
            output.section_identifier != UNKNOWN_SECTION_IDENTIFIER
            and output.section_identifier not in allowed_identifiers
        ):
            raise ValueError("LLM selected a section identifier outside the whitelist")
        return output

    async def _request_with_retry(
        self,
        payload: dict[str, object],
    ) -> BidDocumentSectionSelectionOutput:
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._post(payload)
                if response.status_code in RETRYABLE_SECTION_LLM_STATUS_CODES:
                    last_error = httpx.HTTPStatusError(
                        "retryable DeepSeek response",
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
                    self._retry_backoff_seconds
                    * (RETRY_BACKOFF_EXPONENTIAL_BASE**attempt)
                )
        if last_error is None:
            raise RuntimeError("DeepSeek section request failed without an error")
        raise last_error

    @staticmethod
    def _parse_response(response: httpx.Response) -> BidDocumentSectionSelectionOutput:
        try:
            body = response.json()
            choice = body["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ValueError("LLM JSON output was truncated")
            content = choice["message"]["content"]
        except (AttributeError, IndexError, KeyError, TypeError, json.JSONDecodeError) as error:
            raise ValueError("LLM response contract is invalid") from error
        if not isinstance(content, str) or not content.strip():
            raise ValueError("LLM returned empty JSON content")
        try:
            parsed = json.loads(content)
            return BidDocumentSectionSelectionOutput.model_validate(parsed)
        except (json.JSONDecodeError, ValidationError) as error:
            raise ValueError("LLM returned invalid JSON content") from error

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
