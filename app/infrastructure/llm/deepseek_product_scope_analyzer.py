from __future__ import annotations

import asyncio
import json
from http import HTTPStatus
from typing import TypeVar

import httpx
from pydantic import BaseModel, SecretStr

from app.agents.product_scope_output_schemas import (
    CandidateSelectionOutput,
    EvidenceCandidate,
    ProductExtractionOutput,
)
from app.agents.product_scope_prompts import (
    CANDIDATE_SYSTEM_PROMPT,
    EXTRACTION_SYSTEM_PROMPT,
    TITLE_SYSTEM_PROMPT,
    build_candidate_user_prompt,
    build_extraction_user_prompt,
    build_title_user_prompt,
)
from app.shared.constants import (
    DEFAULT_DEEPSEEK_CHUNK_OVERLAP_CHARACTERS,
    DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
    DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
    DEFAULT_DEEPSEEK_MAX_RETRIES,
    DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
    DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
)


RETRYABLE_LLM_STATUS_CODES = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)
RETRY_BACKOFF_EXPONENTIAL_BASE = 2
ModelT = TypeVar("ModelT", bound=BaseModel)


class DeepSeekProductScopeAnalyzer:
    """通过 DeepSeek JSON Output 调用产品范围分析 Prompt。"""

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
        chunk_overlap_characters: int = DEFAULT_DEEPSEEK_CHUNK_OVERLAP_CHARACTERS,
    ) -> None:
        if chunk_overlap_characters >= max_input_characters:
            raise ValueError("LLM chunk overlap must be smaller than the chunk size")
        self._endpoint = f"{base_url.rstrip('/')}/chat/completions"
        self._api_key = api_key
        self._model = model
        self._client = client
        self._timeout = httpx.Timeout(timeout_seconds)
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_output_tokens = max_output_tokens
        self._max_input_characters = max_input_characters
        self._chunk_overlap_characters = chunk_overlap_characters

    async def judge_document_title(self, document_title: str) -> ProductExtractionOutput:
        return await self._request_json(
            system_prompt=TITLE_SYSTEM_PROMPT,
            user_prompt=build_title_user_prompt(document_title),
            output_type=ProductExtractionOutput,
        )

    async def select_evidence_candidates(
        self,
        candidates: list[EvidenceCandidate],
    ) -> CandidateSelectionOutput:
        combined_selected = []
        reasons: list[str] = []
        for candidate_batch in self._candidate_batches(candidates):
            output = await self._request_json(
                system_prompt=CANDIDATE_SYSTEM_PROMPT,
                user_prompt=build_candidate_user_prompt(candidate_batch),
                output_type=CandidateSelectionOutput,
            )
            allowed = {
                (candidate.block_id, candidate.block_type)
                for candidate in candidate_batch
            }
            if any(
                (selected.block_id, selected.block_type) not in allowed
                for selected in output.selected
            ):
                raise ValueError(
                    "LLM selected an evidence block outside the input whitelist"
                )
            for selected in output.selected:
                if selected not in combined_selected:
                    combined_selected.append(selected)
            if output.reason:
                reasons.append(output.reason)
        return CandidateSelectionOutput(
            selected=combined_selected,
            reason="；".join(reasons) or "没有选中候选",
        )

    async def extract_product_identities(
        self,
        *,
        heading: str,
        content: str,
        block_ids: tuple[str, ...],
    ) -> ProductExtractionOutput:
        outputs: list[ProductExtractionOutput] = []
        for content_chunk in self._content_chunks(content):
            output = await self._request_json(
                system_prompt=EXTRACTION_SYSTEM_PROMPT,
                user_prompt=build_extraction_user_prompt(
                    heading, content_chunk, block_ids
                ),
                output_type=ProductExtractionOutput,
            )
            allowed_block_ids = set(block_ids)
            if any(
                evidence_id not in allowed_block_ids
                for evidence_id in output.evidence_block_ids
            ):
                raise ValueError(
                    "LLM returned an evidence block outside the input whitelist"
                )
            outputs.append(output)
        return self._merge_chunk_outputs(outputs)

    def _candidate_batches(
        self,
        candidates: list[EvidenceCandidate],
    ) -> list[list[EvidenceCandidate]]:
        batches: list[list[EvidenceCandidate]] = []
        current_batch: list[EvidenceCandidate] = []
        for candidate in candidates:
            proposed_batch = [*current_batch, candidate]
            proposed_length = len(build_candidate_user_prompt(proposed_batch))
            if current_batch and proposed_length > self._max_input_characters:
                batches.append(current_batch)
                current_batch = [candidate]
            else:
                current_batch = proposed_batch
        if current_batch:
            batches.append(current_batch)
        return batches

    def _content_chunks(self, content: str) -> list[str]:
        if len(content) <= self._max_input_characters:
            return [content]
        chunks: list[str] = []
        start = 0
        while start < len(content):
            end = min(start + self._max_input_characters, len(content))
            chunks.append(content[start:end])
            if end == len(content):
                break
            start = end - self._chunk_overlap_characters
        return chunks

    @staticmethod
    def _merge_chunk_outputs(
        outputs: list[ProductExtractionOutput],
    ) -> ProductExtractionOutput:
        products_by_key = {}
        evidence_ids: list[str] = []
        for output in outputs:
            if output.decision.value == "UNKNOWN":
                continue
            for product in output.products:
                products_by_key.setdefault(product.normalized_key(), product)
            for evidence_id in output.evidence_block_ids:
                if evidence_id not in evidence_ids:
                    evidence_ids.append(evidence_id)
        products = list(products_by_key.values())
        if not products:
            return ProductExtractionOutput(
                decision="UNKNOWN",
                products=[],
                evidence_block_ids=[],
                reason="所有正文分片均无法确定产品数量",
            )
        if len(products) == 1:
            return ProductExtractionOutput(
                decision="SINGLE",
                products=products,
                evidence_block_ids=evidence_ids,
                reason="所有正文分片合并后只有一个产品标识",
            )
        if any(product.model is None for product in products):
            return ProductExtractionOutput(
                decision="UNKNOWN",
                products=[],
                evidence_block_ids=[],
                reason="多个正文分片没有提取到完整的具体型号",
            )
        return ProductExtractionOutput(
            decision="MULTIPLE",
            products=products,
            evidence_block_ids=evidence_ids,
            reason="多个正文分片合并后存在多个不同具体型号",
        )

    async def _request_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        output_type: type[ModelT],
    ) -> ModelT:
        """在统一尝试预算内完成请求、响应解析和输出结构校验。"""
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
                if response.status_code in RETRYABLE_LLM_STATUS_CODES:
                    last_error = httpx.HTTPStatusError(
                        "retryable DeepSeek response",
                        request=response.request,
                        response=response,
                    )
                else:
                    # 非重试状态码立即失败；成功响应继续执行格式和结构校验。
                    response.raise_for_status()
                    try:
                        return self._parse_json_response(response, output_type)
                    except ValueError as error:
                        # JSON 解码和 Pydantic 校验异常都说明本次模型输出不可用，
                        # 允许重新请求，但不尝试猜测或修补原始模型内容。
                        last_error = error
            except httpx.TransportError as error:
                last_error = error

            if attempt < self._max_retries:
                backoff_seconds = self._retry_backoff_seconds * (
                    RETRY_BACKOFF_EXPONENTIAL_BASE**attempt
                )
                await asyncio.sleep(backoff_seconds)

        if last_error is None:
            raise RuntimeError("DeepSeek request failed without an error")
        raise last_error

    @staticmethod
    def _parse_json_response(
        response: httpx.Response,
        output_type: type[ModelT],
    ) -> ModelT:
        """解析并严格校验单次模型响应，不在此方法内执行网络重试。"""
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
