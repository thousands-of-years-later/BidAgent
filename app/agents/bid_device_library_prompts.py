from __future__ import annotations

import json

from app.business.bid_parsing.tender_device_library import (
    TenderCandidateLine,
    TenderTableCell,
    TenderTableGrid,
    TenderTablePromptGridNormalizer,
)
from app.application.ports.bid_device_library_llm import BidDevicePromptSource
from app.business.bid_parsing.tender_device_library import TenderTableMarkdownSerializer


# 提示词版本会随提取结果一同持久化。文本事实 2.1 明确证据域必含参数且禁止
# 空输出；未变化的识别和判定提示词继续保留原审计版本。
ROOT_OBJECT_PROMPT_VERSION = "2.0"
KEY_VALUE_SEMANTICS_PROMPT_VERSION = "2.1"
HEADER_DECISION_PROMPT_VERSION = "2.2"
# 2.2 把表格设备识别输入收敛为紧凑二维单元格数组，原文不再通过 Markdown
# 与 evidence_cells 重复发送；历史 2.1 结果继续保留原输入契约用于审计。
TABLE_GRID_NORMALIZATION_PROMPT_VERSION = "2.2"
# 2.4 在既有强制二态输出上删除不参与响应的 evidence_cells；历史 2.3 仍代表
# “Markdown + 重复证据数组”的输入格式，不能与新版本共用审计版本号。
SECOND_ROW_CROSS_REFERENCE_PROMPT_VERSION = "2.4"
# 2.5 在 2.4 紧凑 [cell_id,text] 二维数组契约上声明证据必含参数且禁止空输出。
TABLE_FACT_BINDING_PROMPT_VERSION = "2.5"
TABLE_PARAMETER_VISION_PROMPT_VERSION = "1.0"
DEVICE_PARAMETER_TITLE_PROMPT_VERSION = "1.0"
BID_DEVICE_PROMPT_VERSIONS = {
    "identify_lines": ROOT_OBJECT_PROMPT_VERSION,
    "text_facts": KEY_VALUE_SEMANTICS_PROMPT_VERSION,
    "table_header": HEADER_DECISION_PROMPT_VERSION,
    "cross_reference": SECOND_ROW_CROSS_REFERENCE_PROMPT_VERSION,
    "table_device_keyword": TABLE_GRID_NORMALIZATION_PROMPT_VERSION,
    "table_device_vision": ROOT_OBJECT_PROMPT_VERSION,
    "table_parameter_vision": TABLE_PARAMETER_VISION_PROMPT_VERSION,
    "table_facts": TABLE_FACT_BINDING_PROMPT_VERSION,
}
DEVICE_PARAMETER_PROMPT_VERSIONS = {
    "device_parameter_titles": DEVICE_PARAMETER_TITLE_PROMPT_VERSION,
    "text_facts": KEY_VALUE_SEMANTICS_PROMPT_VERSION,
    "table_facts": TABLE_FACT_BINDING_PROMPT_VERSION,
}

# DeepSeek 的 json_object 模式只保证输出合法 JSON，不会替业务模型决定根结构；因此每个
# 操作都必须重复声明根对象规则，避免模型把对象列表直接输出成根数组。
ROOT_OBJECT_REQUIREMENT = "输出根对象必须严格为"
ROOT_ARRAY_PROHIBITION = "不得直接输出根数组"
JSON_ONLY_SUFFIX = (
    "只能输出上述结构的合法 JSON，不得增加字段、解释或 Markdown 代码块。"
)
STATEMENT_SOURCE_FIDELITY_CONTRACT = (
    "statement_text 必须逐字符复制恰好一个输入来源的 text 中连续出现的子串；"
    "空格、编号和标点也属于原文，不得增加、删除或替换任何字符，不得补充主语，"
    "不得拼接不连续片段。source_ids 只填写实际包含该连续子串的一个输入 ID；"
    "无法逐字提取时不要生成该事实。"
)
CONTROL_METADATA_EXCLUSION_CONTRACT = (
    "JSON 键名、ID、控制字段、系统说明和证据域外的值都不是事实证据；"
    "只有同一文本逐字符存在于所引用证据时才允许输出。"
)
SEGMENT_EVIDENCE_BOUNDARY_CONTRACT = (
    "唯一事实证据域是用户输入 JSON 的 evidence_sources 数组元素的 text 值。"
    "control.target_device_name 只用于确定目标设备，不是该设备的事实。"
    + CONTROL_METADATA_EXCLUSION_CONTRACT
)
TABLE_EVIDENCE_BOUNDARY_CONTRACT = (
    "唯一事实证据域是用户输入 JSON 的 table_rows 中每个 [cell_id,text] 的 text 值。"
    "外层数组下标是零基逻辑行号，内层数组顺序是该行单元格阅读顺序；"
    "source_ids 必须引用同一个 [cell_id,text] 中的 cell_id。"
    + CONTROL_METADATA_EXCLUSION_CONTRACT
)
KEY_VALUE_SEMANTICS_CONTRACT = (
    "KEY_VALUE 仅用于原文存在明确键值关系。"
    "key_text 是冒号左侧或字段单元格中的属性名；"
    "value_text 是冒号右侧或对应值单元格中的属性值。"
    "key_text 与 value_text 规范化后不得相同，不得复制同一整句分别填入两个字段。"
    "普通描述、功能要求或完整句子必须输出 STATEMENT。"
    "key_text 和 value_text 都必须逐字符复制证据中的连续子串，"
    "保留原空格、编号和标点；无法明确拆分时输出 STATEMENT。"
)
REQUIRED_FACT_OUTPUT_CONTRACT = (
    "输入证据保证包含目标设备参数，facts 不得为空；必须重新检查全部证据并至少"
    "输出一项符合逐字原文约束的事实，不得用空数组跳过提取。"
)

IDENTIFY_OUTPUT_CONTRACT = (
    f"{ROOT_OBJECT_REQUIREMENT}："
    '{"lines":[{"line_id":"输入 line_id 原值",'
    '"device_names":["输入行中的原文设备名"]}]}。'
    "每个输入 line_id 必须在 lines 中恰好出现一次；该行没有设备时，"
    '对应 device_names 输出 []；输入集合为空时输出 {"lines":[]}。'
    f"{ROOT_ARRAY_PROHIBITION}。"
)
SEGMENT_FACT_OUTPUT_CONTRACT = (
    f"{ROOT_OBJECT_REQUIREMENT}："
    '{"facts":[{"kind":"KEY_VALUE","key_text":"原文键",'
    '"value_text":"原文值","statement_text":null,'
    '"source_ids":["输入 source_id 原值"]}]}，'
    "或在陈述事实场景输出 "
    '{"facts":[{"kind":"STATEMENT","key_text":null,"value_text":null,'
    '"statement_text":"原文句子或子句",'
    '"source_ids":["输入 source_id 原值"]}]}。'
    + STATEMENT_SOURCE_FIDELITY_CONTRACT
    + REQUIRED_FACT_OUTPUT_CONTRACT
    + f"{ROOT_ARRAY_PROHIBITION}。"
)
HEADER_OUTPUT_CONTRACT = (
    f"{ROOT_OBJECT_REQUIREMENT}："
    '{"verdict":"CONTAINS_PARAMETERS"}、{"verdict":"DOES_NOT_CONTAIN"} '
    '或 {"verdict":"UNKNOWN"}。'
    "verdict 只能是 CONTAINS_PARAMETERS、DOES_NOT_CONTAIN 或 UNKNOWN；"
    f"{ROOT_ARRAY_PROHIBITION}。"
)
CROSS_REFERENCE_OUTPUT_CONTRACT = (
    f"{ROOT_OBJECT_REQUIREMENT}："
    '{"verdict":"HAS_REFERENCE"} 或 {"verdict":"NO_REFERENCE"}。'
    "verdict 只能是 HAS_REFERENCE 或 NO_REFERENCE；"
    f"{ROOT_ARRAY_PROHIBITION}。"
)
TABLE_DEVICE_NAME_OUTPUT_CONTRACT = (
    f"{ROOT_OBJECT_REQUIREMENT}："
    '{"devices":[{"device_name":"输入表格中的原文设备名",'
    '"row_index":1,"source_cell_ids":["输入 cell_id 原值"]}]}。'
    "row_index 必须是设备名所在的零基逻辑行号且不能是表头第 0 行；"
    "每个逻辑行最多输出一个设备名；没有设备名或无法确定时输出 "
    '{"devices":[]}。'
    f"{ROOT_ARRAY_PROHIBITION}。"
)
TABLE_DEVICE_CELL_OUTPUT_CONTRACT = (
    f"{ROOT_OBJECT_REQUIREMENT}："
    '{"cells":[{"cell_id":"输入 cell_id 原值",'
    '"device_names":["该格中的原文设备名"]}]}。'
    "每个输入 cell_id 必须在 cells 中恰好出现一次；只能从该格 text 逐字复制设备名；"
    "该格只有标签或无法确定时对应 device_names 输出 []；"
    '输入集合为空时输出 {"cells":[]}。'
    f"{ROOT_ARRAY_PROHIBITION}。"
)
TABLE_FACT_OUTPUT_CONTRACT = (
    f"{ROOT_OBJECT_REQUIREMENT}："
    '{"facts":[{"kind":"KEY_VALUE","key_text":"原文键",'
    '"value_text":"原文值","statement_text":null,'
    '"source_ids":["输入 cell_id 原值"]}]}，'
    "陈述事实使用 "
    '{"facts":[{"kind":"STATEMENT","key_text":null,"value_text":null,'
    '"statement_text":"原文句子或子句","source_ids":["输入 cell_id 原值"]}]}。'
    + STATEMENT_SOURCE_FIDELITY_CONTRACT
    + REQUIRED_FACT_OUTPUT_CONTRACT
    + f"{ROOT_ARRAY_PROHIBITION}。"
)

IDENTIFY_SYSTEM_PROMPT = (
    "你负责判断招标文件候选行是否包含具体医疗设备名称。设备名必须逐字复制输入行，"
    "不能补充型号、上位类别或外部知识。"
    + IDENTIFY_OUTPUT_CONTRACT
    + JSON_ONLY_SUFFIX
)
DEVICE_PARAMETER_TITLE_SYSTEM_PROMPT = (
    "你只负责判断设备参数文件的 TITLE 标题是否包含具体医疗设备名称。"
    "设备名必须从输入标题逐字复制，不得利用正文、文件名或外部知识补全，"
    "不得把“技术参数”、“配置要求”等通用标题当作设备名。"
    + IDENTIFY_OUTPUT_CONTRACT
    + JSON_ONLY_SUFFIX
)
FACT_SYSTEM_PROMPT = (
    "你负责把给定医疗设备区间原子化为事实，并依据原文是否存在明确键值关系选择 "
    "KEY_VALUE 或 STATEMENT。键、值、原句和 source_ids 必须来自输入，禁止改写、"
    "概括或推断。"
    + SEGMENT_EVIDENCE_BOUNDARY_CONTRACT
    + KEY_VALUE_SEMANTICS_CONTRACT
    + SEGMENT_FACT_OUTPUT_CONTRACT
    + JSON_ONLY_SUFFIX
)
HEADER_SYSTEM_PROMPT = (
    "table_markdown 可能包含表格标题、表头或表格正文。\n"
    "根据它判断是否为设备参数相关表格。\n"
    "以下情况输出 CONTAINS_PARAMETERS：\n"
    "- 包含设备技术参数、技术参数规格、参数性能、参数等明确标题；\n"
    "- 表头包含设备参数字段，例如型号、规格、参数、技术要求、性能指标、配置要求、数量等；\n"
    "- 表格内容描述设备规格、性能或配置。\n"
    "以下情况输出 DOES_NOT_CONTAIN：\n"
    "- 明确是联系方式、价格、供应商、评分、商务要求等非参数表。\n"
    "无法判断时输出 UNKNOWN。"
    + HEADER_OUTPUT_CONTRACT
    + JSON_ONLY_SUFFIX
)
CROSS_REFERENCE_SYSTEM_PROMPT = (
    "判断输入 Markdown 中已确认参数表的完整第二逻辑行是否要求跳转、参见或引用文档其他位置。"
    "有则 HAS_REFERENCE，无则 NO_REFERENCE；即使证据不充分也必须根据该行可见文本二选一，"
    "不得输出其他状态。"
    + CROSS_REFERENCE_OUTPUT_CONTRACT
    + JSON_ONLY_SUFFIX
)
TABLE_DEVICE_NAME_SYSTEM_PROMPT = (
    "你负责从已确认包含具体参数的 table_rows 二维表格中逐字识别具体医疗设备名称。"
    "table_rows 外层数组下标是零基逻辑行号，每个单元格严格为 [cell_id,text]；"
    "source_cell_ids 只能引用实际包含设备名的 cell_id。"
    "不得把参数名、品牌、型号、序号或上位类别猜成设备名。任意连续三条逻辑数据行"
    "最多选择一个设备名；不确定时返回空数组。"
    + TABLE_DEVICE_NAME_OUTPUT_CONTRACT
    + JSON_ONLY_SUFFIX
)
TABLE_DEVICE_CELL_SYSTEM_PROMPT = (
    "你只负责从已经确定包含“设备名称”关键词的单个表格单元格中识别具体医疗设备名。"
    "用户输入 JSON 的 cells 数组中每项严格为 [cell_id,text]，输出 cell_id 必须逐字复制"
    "对应输入 ID，设备名必须从同一项 text 中逐字复制。"
    "每个格彼此独立，不得利用其他表格内容、外部知识或控制字段补全名称。"
    + TABLE_DEVICE_CELL_OUTPUT_CONTRACT
    + JSON_ONLY_SUFFIX
)
TABLE_FACT_SYSTEM_PROMPT = (
    "你负责从已按目标设备截断的 table_rows 表中提取该设备的用途、场景、对象或参数。"
    "目标设备与当前表格切片的归属已经由程序确定；即使设备名称单元格为空，只要其他"
    "证据单元格包含具体参数，仍须提取，不得要求目标设备名再次出现在表格证据中。"
    "复制带编号的参数条目时，不得删除条目前导编号，不得把“5.7”改成“.7”，也不得"
    "调整编号、空格或标点；无法逐字复制时宁可不输出该事实。"
    "每个事实一项，禁止提取其他设备、改写、概括或推断。"
    + TABLE_EVIDENCE_BOUNDARY_CONTRACT
    + KEY_VALUE_SEMANTICS_CONTRACT
    + TABLE_FACT_OUTPUT_CONTRACT
    + JSON_ONLY_SUFFIX
)


def _dump(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def serialized_prompt_character_count(system_prompt: str, user_prompt: str) -> int:
    """按实际 messages JSON 序列化结果计数，供分批和最终请求共同使用。"""
    return len(
        _dump(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ]
        )
    )


def build_identify_prompt(lines: tuple[TenderCandidateLine, ...]) -> str:
    return "候选行 JSON：\n" + _dump(
        [
            {
                "line_id": item.line_id,
                "text": item.text,
                "reasons": [reason.value for reason in item.reasons],
            }
            for item in lines
        ]
    )


def build_device_parameter_title_prompt(
    titles: tuple[TenderCandidateLine, ...],
) -> str:
    """设备参数边界识别只外发 TITLE ID 和标题原文。"""

    return _dump(
        {
            "titles": [
                {"title_id": item.line_id, "text": item.text}
                for item in titles
            ]
        }
    )


def build_fact_prompt(device_name: str, items: tuple[BidDevicePromptSource, ...]) -> str:
    """把任务控制字段与唯一事实证据域分开，并直接返回可解析 JSON。"""
    return _dump(
        {
            "control": {"target_device_name": device_name},
            "evidence_sources": [
                {"source_id": item.source_id, "text": item.text} for item in items
            ],
        }
    )


def build_header_prompt(grid: TenderTableGrid) -> str:
    header_grid = _prompt_table_grid(
        TenderTableGrid(block_id=grid.block_id, rows=(grid.rows[0],))
    )
    return _dump(
        {
            "control": {"operation": "assess_parameter_header"},
            "table_markdown": TenderTableMarkdownSerializer().serialize(header_grid),
        }
    )


def build_cross_reference_prompt(cells: tuple[TenderTableCell, ...]) -> str:
    grid = _prompt_table_grid(
        TenderTableGrid(
            block_id=cells[0].source_ref.block_id,
            rows=(cells,),
        )
    )
    return _dump(
        {
            "control": {"operation": "detect_cross_reference"},
            "table_markdown": TenderTableMarkdownSerializer().serialize(grid),
        }
    )


def _compact_table_rows(grid: TenderTableGrid) -> list[list[list[str]]]:
    """用数组位置表达行列，使原文和来源 ID 都只序列化一次。"""
    if not grid.rows:
        # 保持原 Markdown 序列化器的异常边界，禁止空证据形成一次远程请求。
        raise ValueError("cannot serialize an empty table")
    return [
        [[cell.cell_id, cell.text] for cell in row]
        for row in grid.rows
    ]


def _prompt_table_grid(grid: TenderTableGrid) -> TenderTableGrid:
    """所有表格 Prompt 共用同一只读去重投影，底层来源网格保持不变。"""
    return TenderTablePromptGridNormalizer().normalize(grid)


def table_prompt_cells(grid: TenderTableGrid) -> dict[str, TenderTableCell]:
    """返回实际外发单元格白名单，供适配器按同一投影校验 LLM 来源 ID。"""
    prompt_grid = _prompt_table_grid(grid)
    return {
        cell.cell_id: cell
        for row in prompt_grid.rows
        for cell in row
    }


def build_table_device_name_prompt(grid: TenderTableGrid) -> str:
    prompt_grid = _prompt_table_grid(grid)
    return _dump(
        {
            "control": {"operation": "identify_device_names"},
            "table_rows": _compact_table_rows(prompt_grid),
        }
    )


def build_table_device_cell_prompt(
    cells: tuple[TenderTableCell, ...],
) -> str:
    """关键词识别的唯一证据域只包含确定性命中的单元格。"""
    return _dump(
        {
            "control": {
                "operation": "identify_device_names_from_keyword_cells"
            },
            "cells": [[cell.cell_id, cell.text] for cell in cells],
        }
    )


def build_table_fact_prompt(device_name: str, grid: TenderTableGrid) -> str:
    prompt_grid = _prompt_table_grid(grid)
    return _dump(
        {
            "control": {
                "operation": "extract_device_facts",
                "target_device_name": device_name,
                "target_binding_confirmed": True,
            },
            "table_rows": _compact_table_rows(prompt_grid),
        }
    )
