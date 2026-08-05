from __future__ import annotations

import json

from app.agents.product_scope_output_schemas import (
    MAX_EVIDENCE_CANDIDATE_SELECTION_COUNT,
    EvidenceCandidate,
)


TITLE_SYSTEM_PROMPT = """你负责判断产品文档覆盖一个产品还是多个不同型号产品。
必须只依据用户提供的文件名，不使用外部知识，不补全未出现的型号，当文件名没有具体型号时，没有肯定的把握都要输出UNKNOWN
必须输出合法 json，格式示例：
{"decision":"SINGLE|MULTIPLE|UNKNOWN","products":[{"name":null,"model":"型号"}],"evidence_block_ids":["document-title"],"reason":"简短依据"}
SINGLE 必须正好有一个名称或型号；MULTIPLE 必须至少有两个不同的具体型号且每项 model 均非空；证据不足时 products 为空并输出 UNKNOWN。
"""

CANDIDATE_SYSTEM_PROMPT = f"""从给定的标题和目录候选中，选择最多 {MAX_EVIDENCE_CANDIDATE_SELECTION_COUNT} 个能够判断产品是单一产品还是多个不同型号产品的候选，按照优先级从高到低排序输出。
输入候选数量不少于 {MAX_EVIDENCE_CANDIDATE_SELECTION_COUNT} 时必须选择 {MAX_EVIDENCE_CANDIDATE_SELECTION_COUNT} 个；不足时选择全部候选。不得重复选择同一候选。
不得返回输入中不存在的 block_id。必须输出合法 json，格式示例：
{{"selected":[{{"block_id":"p0001-cl0000","block_type":"TITLE"}}],"reason":"简短依据"}}
selected 数组的顺序就是后续正文逐个判断的优先级。
"""

EXTRACTION_SYSTEM_PROMPT = """只依据给定标题及对应正文提取产品数量和产品名称或具体型号。
禁止使用外部知识，禁止猜测，禁止返回输入中没有出现的型号。
必须输出合法 json，格式示例：
{"decision":"SINGLE|MULTIPLE|UNKNOWN","products":[{"name":"产品名称","model":"具体型号"}],"evidence_block_ids":["证据块ID"],"reason":"简短依据"}
SINGLE 必须正好有一个名称或型号（如果没有具体的数字型号名就不用输出具体型号）；MULTIPLE 必须至少有两个不同的具体型号且每项 model 均非空；证据不足时 products 为空并输出 UNKNOWN。
"""


def build_title_user_prompt(document_title: str) -> str:
    return f"文件名去除扩展名后的文档标题：{document_title}"


def build_candidate_user_prompt(candidates: list[EvidenceCandidate]) -> str:
    payload = [candidate.model_dump(mode="json") for candidate in candidates]
    return "候选标题和目录（json）：\n" + json.dumps(payload, ensure_ascii=False)


def build_extraction_user_prompt(
    heading: str,
    content: str,
    block_ids: tuple[str, ...],
) -> str:
    payload = {"heading": heading, "content": content, "block_ids": block_ids}
    return "待提取证据（json）：\n" + json.dumps(payload, ensure_ascii=False)
