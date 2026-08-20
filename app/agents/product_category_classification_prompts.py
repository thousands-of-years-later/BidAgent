from __future__ import annotations

import json


PRODUCT_CATEGORY_DISAMBIGUATION_PROMPT_VERSION = "1.0"
PRODUCT_CATEGORY_DISAMBIGUATION_SYSTEM_PROMPT = """你是产品类别易混边界判定器。
只能依据用户提供的候选类别边界和 Product 原文证据判断，不得使用外部知识。
decision 必须是用户给出的两个完整类别名之一或 UNKNOWN。
选择类别时 evidence_document_ids 必须引用直接支持结论的白名单文档；证据不足时输出 UNKNOWN 且证据数组为空。
只输出 JSON：{"decision":"具体类别名或UNKNOWN","evidence_document_ids":["文档ID"]}。"""


def build_product_category_disambiguation_user_prompt(
    *,
    product_name: str,
    product_model: str | None,
    category_a_name: str,
    category_a_features: tuple[str, ...],
    category_b_name: str,
    category_b_features: tuple[str, ...],
    documents: tuple[dict[str, str], ...],
) -> str:
    """使用 JSON 渲染动态输入，避免类别方向或证据边界在模板中发生漂移。"""
    payload = {
        "product": {"name": product_name, "model": product_model},
        "candidate_categories": [
            {"name": category_a_name, "boundary_features": list(category_a_features)},
            {"name": category_b_name, "boundary_features": list(category_b_features)},
        ],
        "evidence_documents": list(documents),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
