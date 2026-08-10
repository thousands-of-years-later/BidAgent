from __future__ import annotations

import json

from app.agents.product_model_scope_output_schemas import BodyScopeInputBlock


BODY_SCOPE_SYSTEM_PROMPT = """你负责拆分多型号产品文档中的正文事实，只能依据用户提供的累计正文，不得使用外部知识或补充型号。
若信息尚未完整且 allow_need_more=true，输出 NEED_MORE，fragments 必须为空；若 allow_need_more=false，必须输出 COMPLETE。
COMPLETE 时把内容拆为两类：INHERITED 表示属于上文标题的内容，models 必须为空；MODEL_FACT 表示正文中明确提到的型号事实，models 必须从 all_models 白名单中原样选择、与白名单文本格式完全相同（不得缩写、拆分、增删空格、改变大小写或使用任何变体写法），且只能选择正文中实际明确提到的型号。不得遗漏输入中的事实，不得生成输入中不存在的事实。
必须原样返回全部 evidence_block_ids，并输出合法 JSON：
{"decision":"NEED_MORE|COMPLETE","fragments":[{"category":"INHERITED|MODEL_FACT","content":"事实内容","models":["具体型号"]}],"evidence_block_ids":["输入块ID"],"reason":"简短依据"}
"""


def build_body_scope_user_prompt(
    *,
    heading: str | None,
    inherited_models: tuple[str, ...],
    all_models: tuple[str, ...],
    blocks: tuple[BodyScopeInputBlock, ...],
    allow_need_more: bool,
) -> str:
    payload = {
        "heading": heading,
        "inherited_models": inherited_models,
        "all_models": all_models,
        "allow_need_more": allow_need_more,
        "blocks": [block.model_dump(mode="json") for block in blocks],
    }
    return "待判断累计正文（json）：\n" + json.dumps(payload, ensure_ascii=False)
