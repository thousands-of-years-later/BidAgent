from __future__ import annotations

import asyncio
import json
from http import HTTPStatus
from typing import TypeVar

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from app.agents.bid_device_category_classification_output_schemas import (
    BidDeviceCategoryAgentOutput,
    BidDeviceSemanticFeatureMappingOutput,
)
from app.agents.bid_device_category_classification_prompts import (
    BID_DEVICE_CATEGORY_DISAMBIGUATION_SYSTEM_PROMPT,
    BID_DEVICE_SEMANTIC_MAPPING_SYSTEM_PROMPT,
    build_bid_device_category_disambiguation_user_prompt,
    build_bid_device_semantic_mapping_user_prompt,
)
from app.domain.bid_device_category_classification import (
    BidDeviceCategoryCandidate,
    BidDeviceCategoryDecision,
    BidDeviceCategoryScoringDecision,
    BidDeviceSemanticFeature,
)
from app.domain.bid_device_library import TenderDeviceFact
from app.shared.constants import (
    DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
    DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
    DEFAULT_DEEPSEEK_MAX_RETRIES,
    DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
    DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
)


TOutput = TypeVar("TOutput", bound=BaseModel)
DEVICE_CATEGORY_LLM_BACKOFF_BASE = 2
DEVICE_CATEGORY_LLM_RETRYABLE_STATUS_CODES = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)


class DeepSeekBidDeviceCategoryAgent:
    """以两个严格 JSON 调用完成事实归组和 KNN Top2 消歧。"""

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
            raise ValueError("DeepSeek device category endpoint and model must not be blank")
        if (
            timeout_seconds <= 0
            or max_retries < 0
            or retry_backoff_seconds < 0
            or max_output_tokens <= 0
            or max_input_characters <= 0
        ):
            raise ValueError("DeepSeek device category configuration is invalid")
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

    async def map_features(
        self,
        *,
        device_name: str,
        facts: tuple[TenderDeviceFact, ...],
    ) -> BidDeviceSemanticFeatureMappingOutput:
        if not facts:
            raise ValueError("semantic mapping requires at least one fact")
        user_prompt = build_bid_device_semantic_mapping_user_prompt(
            device_name=device_name,
            facts=facts,
        )
        output = await self._complete(
            system_prompt=BID_DEVICE_SEMANTIC_MAPPING_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            output_type=BidDeviceSemanticFeatureMappingOutput,
        )
        allowed_ids = {fact.id for fact in facts}
        if any(
            fact_id not in allowed_ids
            for feature in output.features
            for fact_id in feature.fact_ids
        ):
            raise ValueError("semantic mapping evidence is outside the fact whitelist")
        return output

    async def disambiguate(
        self,
        *,
        device_name: str,
        semantic_features: tuple[BidDeviceSemanticFeature, ...],
        category_a: BidDeviceCategoryCandidate,
        category_b: BidDeviceCategoryCandidate,
        scoring: BidDeviceCategoryScoringDecision,
    ) -> BidDeviceCategoryAgentOutput:
        if not semantic_features or category_a.category_id == category_b.category_id:
            raise ValueError("device category disambiguation input is invalid")
        user_prompt = build_bid_device_category_disambiguation_user_prompt(
            device_name=device_name,
            semantic_features=semantic_features,
            category_a=category_a,
            category_b=category_b,
            scoring=scoring,
        )
        output = await self._complete(
            system_prompt=BID_DEVICE_CATEGORY_DISAMBIGUATION_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            output_type=BidDeviceCategoryAgentOutput,
        )
        candidate_ids = {category_a.category_id, category_b.category_id}
        if (
            output.decision is BidDeviceCategoryDecision.CATEGORY
            and output.category_id not in candidate_ids
        ):
            raise ValueError("device category LLM decision is outside the Top2 whitelist")
        allowed_fact_ids = {
            fact_id for feature in semantic_features for fact_id in feature.fact_ids
        }
        if not set(output.evidence_fact_ids).issubset(allowed_fact_ids):
            raise ValueError("device category LLM evidence is outside the fact whitelist")
        allowed_aspects = {feature.aspect for feature in semantic_features}
        if not set(output.matched_aspects).issubset(allowed_aspects):
            raise ValueError("device category LLM aspect is outside the sparse whitelist")
        return output

    async def _complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        output_type: type[TOutput],
    ) -> TOutput:
        if len(user_prompt) > self._max_input_characters:
            raise ValueError("DeepSeek device category input exceeds configured limit")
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
                if response.status_code in DEVICE_CATEGORY_LLM_RETRYABLE_STATUS_CODES:
                    last_error = httpx.HTTPStatusError(
                        "retryable DeepSeek device category response",
                        request=response.request,
                        response=response,
                    )
                else:
                    response.raise_for_status()
                    try:
                        return self._parse_response(response, output_type)
                    except ValueError as error:
                        last_error = error
            except httpx.TransportError as error:
                last_error = error
            if attempt < self._max_retries:
                await asyncio.sleep(
                    self._retry_backoff_seconds
                    * (DEVICE_CATEGORY_LLM_BACKOFF_BASE**attempt)
                )
        if last_error is None:
            raise RuntimeError("DeepSeek device category request failed without an error")
        raise last_error

    @staticmethod
    def _parse_response(
        response: httpx.Response,
        output_type: type[TOutput],
    ) -> TOutput:
        try:
            choice = response.json()["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ValueError("DeepSeek device category JSON output was truncated")
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("DeepSeek device category JSON output is blank")
            return output_type.model_validate(json.loads(content))
        except (
            KeyError,
            IndexError,
            TypeError,
            json.JSONDecodeError,
            ValidationError,
        ) as error:
            raise ValueError(
                "DeepSeek device category response contract is invalid"
            ) from error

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

