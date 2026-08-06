from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from http import HTTPStatus
from typing import TypeVar

import httpx
from pydantic import BaseModel, SecretStr

from app.agents.product_model_scope_output_schemas import (
    BodyScopeDecision,
    BodyScopeFragmentCategory,
    BodyScopeInputBlock,
    BodyScopeOutput,
    HeadingScopeOutput,
)
from app.agents.product_model_scope_prompts import (
    BODY_SCOPE_SYSTEM_PROMPT,
    HEADING_SCOPE_SYSTEM_PROMPT,
    build_body_scope_user_prompt,
    build_heading_scope_user_prompt,
)
from app.domain.product_model_scope import normalized_model_key
from app.shared.constants import (
    DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
    DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
    DEFAULT_DEEPSEEK_MAX_RETRIES,
    DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
    DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
)


RETRYABLE_MODEL_SCOPE_LLM_STATUS_CODES = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)
MODEL_SCOPE_RETRY_BACKOFF_EXPONENTIAL_BASE = 2
ModelT = TypeVar("ModelT", bound=BaseModel)


class DeepSeekProductModelScopeAnalyzer:
    """通过 DeepSeek JSON Output 执行逐块具体型号适用范围鉴别。"""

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

    async def judge_heading_scope(
        self,
        *,
        block_id: str,
        title: str,
        inherited_models: tuple[str, ...],
        all_models: tuple[str, ...],
    ) -> HeadingScopeOutput:
        user_prompt = build_heading_scope_user_prompt(
            block_id=block_id,
            title=title,
            inherited_models=inherited_models,
            all_models=all_models,
        )

        def validate(output: HeadingScopeOutput) -> None:
            if output.evidence_block_id != block_id:
                raise ValueError("LLM returned an invalid heading evidence block")
            allowed = {normalized_model_key(model) for model in all_models}
            returned = {normalized_model_key(model) for model in output.models}
            if not returned.issubset(allowed):
                raise ValueError("LLM heading model is outside the whitelist")

        return await self._request_json(
            system_prompt=HEADING_SCOPE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            output_type=HeadingScopeOutput,
            validator=validate,
        )

    async def classify_body_scope(
        self,
        *,
        heading: str | None,
        inherited_models: tuple[str, ...],
        mentioned_models: tuple[str, ...],
        all_models: tuple[str, ...],
        blocks: tuple[BodyScopeInputBlock, ...],
        allow_need_more: bool,
    ) -> BodyScopeOutput:
        if not blocks:
            raise ValueError("body scope analysis requires at least one text block")
        user_prompt = build_body_scope_user_prompt(
            heading=heading,
            inherited_models=inherited_models,
            mentioned_models=mentioned_models,
            all_models=all_models,
            blocks=blocks,
            allow_need_more=allow_need_more,
        )
        expected_ids = tuple(block.block_id for block in blocks)
        mentioned = {normalized_model_key(model) for model in mentioned_models}
        allowed = {normalized_model_key(model) for model in all_models}

        def validate(output: BodyScopeOutput) -> None:
            if output.evidence_block_ids != expected_ids:
                raise ValueError("LLM returned invalid body evidence block ids")
            if not allow_need_more and output.decision is BodyScopeDecision.NEED_MORE:
                raise ValueError("LLM must complete after all section body was supplied")
            for fragment in output.fragments:
                if fragment.category is not BodyScopeFragmentCategory.MODEL_FACT:
                    continue
                returned = {
                    normalized_model_key(model) for model in fragment.models
                }
                if not returned.issubset(allowed) or not returned.issubset(mentioned):
                    raise ValueError("LLM body model is outside mentioned whitelist")

        return await self._request_json(
            system_prompt=BODY_SCOPE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            output_type=BodyScopeOutput,
            validator=validate,
        )

    async def _request_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        output_type: type[ModelT],
        validator: Callable[[ModelT], None],
    ) -> ModelT:
        """在统一预算内请求、解析和校验，且绝不截断逐块鉴别输入。"""
        if len(user_prompt) > self._max_input_characters:
            raise ValueError("model scope prompt exceeds configured input limit")
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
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
                if response.status_code in RETRYABLE_MODEL_SCOPE_LLM_STATUS_CODES:
                    last_error = httpx.HTTPStatusError(
                        "retryable DeepSeek response",
                        request=response.request,
                        response=response,
                    )
                else:
                    response.raise_for_status()
                    try:
                        parsed = self._parse_json_response(response, output_type)
                        validator(parsed)
                        return parsed
                    except ValueError as error:
                        last_error = error
            except httpx.TransportError as error:
                last_error = error

            if attempt < self._max_retries:
                backoff_seconds = self._retry_backoff_seconds * (
                    MODEL_SCOPE_RETRY_BACKOFF_EXPONENTIAL_BASE**attempt
                )
                await asyncio.sleep(backoff_seconds)

        if last_error is None:
            raise RuntimeError("DeepSeek model scope request failed without an error")
        raise last_error

    @staticmethod
    def _parse_json_response(
        response: httpx.Response,
        output_type: type[ModelT],
    ) -> ModelT:
        try:
            body = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("LLM response body is not valid JSON") from error
        try:
            choice = body["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ValueError("LLM JSON output was truncated")
            content = choice["message"]["content"]
        except (AttributeError, KeyError, IndexError, TypeError) as error:
            raise ValueError("LLM response contract is invalid") from error
        if not isinstance(content, str) or not content.strip():
            raise ValueError("LLM returned empty JSON content")
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as error:
            raise ValueError("LLM returned invalid JSON content") from error
        return output_type.model_validate(parsed)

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
