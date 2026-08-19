from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from app.infrastructure.search.compatible_rerank_client import CompatibleRerankClient


@pytest.mark.asyncio
async def test_rerank_client_sends_compatible_contract_and_orders_results() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 1, "relevance_score": 0.9},
                    {"index": 0, "relevance_score": 0.3},
                ]
            },
            request=request,
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://rerank.test"
    ) as client:
        reranker = CompatibleRerankClient(
            base_url="http://rerank.test/v1",
            api_key=SecretStr("secret"),
            model="gte-rerank-v2",
            client=client,
            max_retries=0,
        )
        results = await reranker.rerank(
            query="核心功能是什么",
            documents=("文档一", "文档二"),
            top_n=2,
        )

    assert [(item.index, item.score) for item in results] == [(1, 0.9), (0, 0.3)]
    assert requests[0].url.path == "/v1/reranks"
    assert requests[0].headers["Authorization"] == "Bearer secret"
    assert json.loads(requests[0].content) == {
        "model": "gte-rerank-v2",
        "query": "核心功能是什么",
        "documents": ["文档一", "文档二"],
        "top_n": 2,
        "return_documents": False,
    }


@pytest.mark.asyncio
async def test_rerank_client_rejects_duplicate_or_out_of_range_results() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 0, "relevance_score": 0.8},
                    {"index": 0, "relevance_score": 0.7},
                ]
            },
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        reranker = CompatibleRerankClient(
            base_url="http://rerank.test",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="distinct"):
            await reranker.rerank(query="问题", documents=("一", "二"), top_n=2)
