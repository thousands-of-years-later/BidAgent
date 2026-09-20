from __future__ import annotations

import asyncio
import json
from http import HTTPStatus

import httpx
from pydantic import SecretStr, ValidationError

from app.agents.bid_device_product_compliance_output_schemas import ComplianceAgentTurn
from app.agents.bid_device_product_compliance_prompts import (
    BID_DEVICE_PRODUCT_COMPLIANCE_SYSTEM_PROMPT,
    build_bid_device_product_compliance_user_prompt,
)
from app.application.evaluate_bid_device_product_compliance import ComplianceAgentContext
from app.shared.constants import (
    DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
    DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
    DEFAULT_DEEPSEEK_MAX_RETRIES,
    DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
    DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
)


COMPLIANCE_LLM_BACKOFF_BASE = 2
COMPLIANCE_LLM_RETRYABLE_STATUS_CODES = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)


class DeepSeekBidDeviceProductComplianceAgent:
    """通过 DeepSeek 严格 JSON 单轮选择受控 Agent 动作。"""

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
        endpoint = base_url.strip().rstrip("/")
        normalized_model = model.strip()
        if not endpoint or not normalized_model:
            raise ValueError("DeepSeek compliance endpoint and model must not be blank")
        if (
            timeout_seconds <= 0
            or max_retries < 0
            or retry_backoff_seconds < 0
            or max_output_tokens <= 0
            or max_input_characters <= 0
        ):
            raise ValueError("DeepSeek compliance configuration is invalid")
        self._endpoint = f"{endpoint}/chat/completions"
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

    async def next_action(
        self,
        context: ComplianceAgentContext,
    ) -> ComplianceAgentTurn:
        user_prompt = build_bid_device_product_compliance_user_prompt(context)
        if len(user_prompt) > self._max_input_characters:
            raise ValueError("DeepSeek compliance input exceeds configured limit")
        payload = {
            "model": self._model,
            "messages": [
                {
                    "role": "system",
                    "content": BID_DEVICE_PRODUCT_COMPLIANCE_SYSTEM_PROMPT,
                },
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "max_tokens": self._max_output_tokens,
        }
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._post(payload)
                if response.status_code in COMPLIANCE_LLM_RETRYABLE_STATUS_CODES:
                    last_error = httpx.HTTPStatusError(
                        "retryable DeepSeek compliance response",
                        request=response.request,
                        response=response,
                    )
                else:
                    response.raise_for_status()
                    try:
                        return self._parse(response)
                    except ValueError as error:
                        last_error = error
            except httpx.TransportError as error:
                last_error = error
            if attempt < self._max_retries:
                await asyncio.sleep(
                    self._retry_backoff_seconds * (COMPLIANCE_LLM_BACKOFF_BASE**attempt)
                )
        if last_error is None:  # pragma: no cover
            raise RuntimeError("DeepSeek compliance request failed without an error")
        raise last_error

    @staticmethod
    def _parse(response: httpx.Response) -> ComplianceAgentTurn:
        try:
            choice = response.json()["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ValueError("DeepSeek compliance JSON output was truncated")
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("DeepSeek compliance JSON output is blank")
            return ComplianceAgentTurn.model_validate(json.loads(content))
        except (
            KeyError,
            IndexError,
            TypeError,
            json.JSONDecodeError,
            ValidationError,
        ) as error:
            raise ValueError("DeepSeek compliance response contract is invalid") from error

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
