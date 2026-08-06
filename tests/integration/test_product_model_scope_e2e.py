from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from app.business.product_parsing.model_scope_classifier import (
    ModelScopeDocumentTransformer,
)
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
    DocumentPaginationKind,
)
from app.infrastructure.llm.deepseek_product_model_scope_analyzer import (
    DeepSeekProductModelScopeAnalyzer,
)


pytestmark = pytest.mark.integration


def _block(
    block_id: str,
    block_type: DocumentBlockType,
    text: str,
    *,
    level: int | None = None,
) -> DocumentBlock:
    return DocumentBlock(
        id=block_id,
        type=block_type,
        text=text,
        level=level,
        source=DocumentBlockSource(
            artifact="document.json",
            source_pointer=f"/{block_id}",
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pagination_kind,physical_page_number",
    [
        (DocumentPaginationKind.PHYSICAL, 1),
        (DocumentPaginationKind.STRUCTURAL, None),
    ],
)
async def test_real_llm_adapter_and_transformer_generate_scoped_document_for_pdf_and_docx(
    pagination_kind: DocumentPaginationKind,
    physical_page_number: int | None,
) -> None:
    document = DocumentIR(
        schema_version="2.0",
        document_id="document-1",
        parser_name=("MinerU" if physical_page_number else "python-docx"),
        parser_version="test",
        parser_backend="test",
        pagination_kind=pagination_kind,
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=physical_page_number,
                blocks=(
                    _block("index", DocumentBlockType.INDEX, "目录"),
                    _block("h1", DocumentBlockType.TITLE, "M1 与 M2", level=1),
                    _block("t1", DocumentBlockType.TEXT, "M1具有以下功能："),
                    _block("t2", DocumentBlockType.LIST, "自动分析"),
                    _block("table", DocumentBlockType.TABLE, "M2 | 参数20"),
                    _block("image", DocumentBlockType.IMAGE, "image.png"),
                ),
            ),
        ),
    )

    async def respond(request: httpx.Request) -> httpx.Response:
        request_payload = json.loads(request.content)
        user_prompt = request_payload["messages"][1]["content"]
        evidence = json.loads(user_prompt.split("\n", maxsplit=1)[1])
        if "title" in evidence:
            output = {
                "decision": "EXPLICIT",
                "models": ["M1", "M2"],
                "evidence_block_id": "h1",
                "reason": "标题出现两个型号",
            }
        elif len(evidence["blocks"]) == 1:
            output = {
                "decision": "NEED_MORE",
                "fragments": [],
                "evidence_block_ids": ["t1"],
                "reason": "需要下文",
            }
        else:
            output = {
                "decision": "COMPLETE",
                "fragments": [
                    {
                        "category": "MODEL_FACT",
                        "content": "M1具有自动分析功能。",
                        "models": ["M1"],
                    }
                ],
                "evidence_block_ids": ["t1", "t2"],
                "reason": "事实完整",
            }
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(output, ensure_ascii=False)
                        },
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductModelScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
        )
        result = await ModelScopeDocumentTransformer(analyzer).transform(
            document,
            models=("M1", "M2"),
        )

    blocks = result.pages[0].blocks
    assert [block.id for block in blocks] == ["h1", "t1-scope-01", "table"]
    assert blocks[1].applicable_models == ("M1",)
    assert blocks[1].source_block_ids == ("t1", "t2")
    assert blocks[2].applicable_models == ("M2",)
