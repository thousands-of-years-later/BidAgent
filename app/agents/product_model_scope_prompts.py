from __future__ import annotations

import json

from app.agents.product_model_scope_output_schemas import BodyScopeInputBlock


HEADING_SCOPE_SYSTEM_PROMPT = """你负责判断多型号产品文档中单个标题的适用型号范围。
只能使用用户给出的标题和型号白名单，不得使用外部知识或补充型号。每个标题都必须判断。
标题中出现具体白名单型号时输出 EXPLICIT，并返回标题实际出现的全部具体型号；否则输出 INHERIT 且 models 为空。
必须输出合法 JSON：
{"decision":"INHERIT|EXPLICIT","models":["具体型号"],"evidence_block_id":"输入块ID","reason":"简短依据"}
"""

BODY_SCOPE_SYSTEM_PROMPT = """你负责拆分多型号产品文档中的正文事实，只能依据用户提供的累计正文，不得使用外部知识或补充型号。
若信息尚未完整且 allow_need_more=true，输出 NEED_MORE，fragments 必须为空；若 allow_need_more=false，必须输出 COMPLETE。
COMPLETE 时把内容拆为两类：INHERITED 表示属于标题继承型号范围的通用内容，models 必须为空；MODEL_FACT 表示正文明确提到的型号事实，models 必须是输入 mentioned_models 的子集。不得遗漏输入中的事实，不得生成输入中不存在的事实。
必须原样返回全部 evidence_block_ids，并输出合法 JSON：
{"decision":"NEED_MORE|COMPLETE","fragments":[{"category":"INHERITED|MODEL_FACT","content":"事实内容","models":["具体型号"]}],"evidence_block_ids":["输入块ID"],"reason":"简短依据"}
"""


def build_heading_scope_user_prompt(
    *,
    block_id: str,
    title: str,
    inherited_models: tuple[str, ...],
    all_models: tuple[str, ...],
) -> str:
    payload = {
        "block_id": block_id,
        "title": title,
        "inherited_models": inherited_models,
        "all_models": all_models,
    }
    return "待判断标题（json）：\n" + json.dumps(payload, ensure_ascii=False)


def build_body_scope_user_prompt(
    *,
    heading: str | None,
    inherited_models: tuple[str, ...],
    mentioned_models: tuple[str, ...],
    all_models: tuple[str, ...],
    blocks: tuple[BodyScopeInputBlock, ...],
    allow_need_more: bool,
) -> str:
    payload = {
        "heading": heading,
        "inherited_models": inherited_models,
        "mentioned_models": mentioned_models,
        "all_models": all_models,
        "allow_need_more": allow_need_more,
        "blocks": [block.model_dump(mode="json") for block in blocks],
    }
    return "待判断累计正文（json）：\n" + json.dumps(payload, ensure_ascii=False)
