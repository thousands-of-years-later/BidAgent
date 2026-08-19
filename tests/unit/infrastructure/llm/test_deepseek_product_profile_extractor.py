from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr

from app.domain.product_profile import ProductProfileAspect, ProductSemanticCandidate
from app.infrastructure.llm.deepseek_product_profile_extractor import (
    DeepSeekProductProfileExtractor,
)


def _candidate(document_id: str) -> ProductSemanticCandidate:
    return ProductSemanticCandidate(
        document_id=document_id,
        sequence_no=1,
        semantic_text="支持连续心电监测",
        source_hash="a" * 64,
        generation=1,
        bm25_score=1.2,
        vector_similarity=0.8,
    )


@pytest.mark.asyncio
async def test_profile_extractor_returns_strict_json_with_whitelisted_evidence() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": (
                                '{"content":"连续监测心电",'
                                '"evidence_document_ids":["product-semantic:1:1"]}'
                            )
                        },
                    }
                ]
            },
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        extractor = DeepSeekProductProfileExtractor(
            base_url="http://deepseek.test",
            api_key=SecretStr("secret"),
            model="deepseek-test",
            client=client,
            max_retries=0,
        )
        output = await extractor.extract(
            product_name="监护仪",
            product_model="M1",
            aspect=ProductProfileAspect.功能,
            query="核心功能是什么",
            candidates=(_candidate("product-semantic:1:1"),),
        )

    assert output.content == "连续监测心电"


@pytest.mark.asyncio
async def test_profile_extractor_rejects_evidence_outside_rerank_top_five() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": (
                                '{"content":"猜测内容",'
                                '"evidence_document_ids":["not-allowed"]}'
                            )
                        },
                    }
                ]
            },
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        extractor = DeepSeekProductProfileExtractor(
            base_url="http://deepseek.test",
            api_key=SecretStr("secret"),
            model="deepseek-test",
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="outside"):
            await extractor.extract(
                product_name="监护仪",
                product_model=None,
                aspect=ProductProfileAspect.功能,
                query="核心功能是什么",
                candidates=(_candidate("product-semantic:1:1"),),
            )
