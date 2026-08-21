from __future__ import annotations

import json

from app.domain.bid_document_section import TenderTopLevelSection


BID_DOCUMENT_SECTION_PROMPT_VERSION = "1.1"
BID_DOCUMENT_SECTION_SYSTEM_PROMPT = """你负责从招标文件的目录候选条目中，唯一确定最可能包含设备参数要求的章节。
设备参数要求可能以采购需求表、设备清单、货物需求、技术参数、技术规格、技术要求、招标内容等名称出现。必须结合全部目录候选进行判断，只能使用输入信息，不得补充外部知识。
只有能够唯一确定时才选择；多个章节都可能包含或证据不足时输出 UNKNOWN。
只能输出合法 JSON，且只能包含 section_identifier 一个字段。该字段必须逐字复制输入中的 section_identifier，或为 UNKNOWN。禁止输出章节标题、页码、解释、多个标识或额外字段。
示例一：第一章 投标邀请；第二章 投标人须知；第三章 招标内容与技术要求。输出：{"section_identifier":"第三章"}
示例二：第一部分 招标公告；第二部分 编制和提交采购响应文件须知；第三部分 评分办法和评分标准；第四部分 项目技术规范和服务要求；第五部分 采购合同的一般和特殊条款；第六部分 应提交的有关格式范例；第七部分 采购需求表。输出：{"section_identifier":"第七部分"}
"""


def build_bid_document_section_user_prompt(
    sections: tuple[TenderTopLevelSection, ...],
) -> str:
    """仅发送章节标识和去页码标题，不发送内部块 ID。"""
    payload = [
        {
            "section_identifier": section.identifier,
            "title": section.title,
        }
        for section in sections
    ]
    return "招标文件目录候选（JSON）：\n" + json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )
