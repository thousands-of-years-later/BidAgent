from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from app.domain.product_profile import ProductProfileAspect


PRODUCT_PROFILE_BM25_QUERIES: Mapping[ProductProfileAspect, str] = {
    ProductProfileAspect.功能: "功能",
    ProductProfileAspect.用途: "用途",
    ProductProfileAspect.适用场景: "适用场景",
    ProductProfileAspect.适用对象: "适用对象",
    ProductProfileAspect.核心技术: "核心技术",
}

PRODUCT_PROFILE_VECTOR_QUERIES: Mapping[ProductProfileAspect, str] = {
    ProductProfileAspect.功能: "该产品具备什么核心功能？可以检测、监测、治疗、分析或完成什么任务？",
    ProductProfileAspect.用途: "该产品的主要用途和作用是什么？用于解决什么问题、达到什么目的？",
    ProductProfileAspect.适用场景: "该产品适用于什么使用环境、场所、科室或工作场景？",
    ProductProfileAspect.适用对象: "该产品面向什么对象、人群、患者、用户或目标对象？",
    ProductProfileAspect.核心技术: "该产品采用什么核心技术、工作原理、检测方式或技术手段？",
}

PRODUCT_PROFILE_EXTRACTION_SYSTEM_PROMPT = """你负责从给定的产品原文证据中提取指定方面的产品画像。
只能依据用户提供的候选文档，不得使用外部知识，不得猜测或补全原文没有表达的事实。
内容应简洁合并重复事实；evidence_document_ids 只能引用确实支持内容的输入文档 ID。
有可靠内容时输出：{"content":"画像内容","evidence_document_ids":["文档ID"]}
证据不足时必须输出：{"content":null,"evidence_document_ids":[]}
必须输出合法 JSON，不得输出其他文字。
"""


def build_product_profile_extraction_user_prompt(
    *,
    product_name: str,
    product_model: str | None,
    aspect: ProductProfileAspect,
    query: str,
    documents: Sequence[Mapping[str, object]],
) -> str:
    """把产品身份、目标方面和已 rerank 的白名单证据编码为稳定 JSON。"""
    payload = {
        "product_name": product_name,
        "product_model": product_model,
        "aspect": aspect.value,
        "question": query,
        "documents": list(documents),
    }
    return "待提取产品画像证据（json）：\n" + json.dumps(payload, ensure_ascii=False)
