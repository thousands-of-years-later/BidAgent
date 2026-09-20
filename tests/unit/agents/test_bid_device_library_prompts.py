from __future__ import annotations

import json

import pytest

from app.agents.bid_device_library_prompts import (
    BID_DEVICE_PROMPT_VERSIONS,
    DEVICE_PARAMETER_PROMPT_VERSIONS,
    CROSS_REFERENCE_SYSTEM_PROMPT,
    DEVICE_PARAMETER_TITLE_SYSTEM_PROMPT,
    FACT_SYSTEM_PROMPT,
    HEADER_SYSTEM_PROMPT,
    IDENTIFY_SYSTEM_PROMPT,
    TABLE_DEVICE_NAME_SYSTEM_PROMPT,
    TABLE_FACT_SYSTEM_PROMPT,
    build_fact_prompt,
    build_cross_reference_prompt,
    build_device_parameter_title_prompt,
    build_header_prompt,
    build_table_device_name_prompt,
    build_table_device_cell_prompt,
    build_table_fact_prompt,
    TABLE_DEVICE_CELL_SYSTEM_PROMPT,
)
from app.application.ports.bid_device_library_llm import BidDevicePromptSource
from app.business.bid_parsing.tender_device_library import (
    CandidateReason,
    TenderCandidateLine,
    TenderTableCell,
    TenderTableGrid,
    TenderTableGridParser,
)
from app.domain.bid_device_library import TenderSourceReference
from app.domain.document_ir import DocumentBlock, DocumentBlockSource, DocumentBlockType


ROOT_OBJECT_PROMPT_VERSION = "2.0"
KEY_VALUE_SEMANTICS_PROMPT_VERSION = "2.1"
TABLE_GRID_NORMALIZATION_PROMPT_VERSION = "2.2"
HEADER_DECISION_PROMPT_VERSION = "2.2"
SECOND_ROW_CROSS_REFERENCE_PROMPT_VERSION = "2.4"
TABLE_FACT_BINDING_PROMPT_VERSION = "2.5"
TABLE_PARAMETER_VISION_PROMPT_VERSION = "1.0"
ROOT_OBJECT_REQUIREMENT = "输出根对象必须严格为"
ROOT_ARRAY_PROHIBITION = "不得直接输出根数组"
TARGET_DEVICE_NAME = "消化内镜洗消机"
SOURCE_ID = "docx-b000134:table"
SOURCE_TEXT = "清洗槽容量：不少于20L"


def test_all_device_library_prompt_versions_record_contract_upgrade() -> None:
    """提示词版本必须精确记录各操作实际采用的最新输入输出契约。"""
    assert BID_DEVICE_PROMPT_VERSIONS == {
        "identify_lines": ROOT_OBJECT_PROMPT_VERSION,
        "text_facts": KEY_VALUE_SEMANTICS_PROMPT_VERSION,
        "table_header": HEADER_DECISION_PROMPT_VERSION,
        "cross_reference": SECOND_ROW_CROSS_REFERENCE_PROMPT_VERSION,
        "table_device_keyword": TABLE_GRID_NORMALIZATION_PROMPT_VERSION,
        "table_device_vision": ROOT_OBJECT_PROMPT_VERSION,
        "table_parameter_vision": TABLE_PARAMETER_VISION_PROMPT_VERSION,
        "table_facts": TABLE_FACT_BINDING_PROMPT_VERSION,
    }
    assert DEVICE_PARAMETER_PROMPT_VERSIONS == {
        "device_parameter_titles": "1.0",
        "text_facts": KEY_VALUE_SEMANTICS_PROMPT_VERSION,
        "table_facts": TABLE_FACT_BINDING_PROMPT_VERSION,
    }


def test_device_parameter_title_prompt_is_title_only_and_source_faithful() -> None:
    line = TenderCandidateLine(
        line_id="title-1:title",
        text="监护仪技术参数",
        reasons=(CandidateReason.TITLE,),
        order=1,
        source_ref=TenderSourceReference(
            block_id="title-1",
            source_pointer="/title-1",
        ),
    )

    payload = json.loads(build_device_parameter_title_prompt((line,)))

    assert payload == {
        "titles": [
            {"title_id": "title-1:title", "text": "监护仪技术参数"}
        ]
    }
    assert "逐字复制" in DEVICE_PARAMETER_TITLE_SYSTEM_PROMPT
    assert "不得利用正文" in DEVICE_PARAMETER_TITLE_SYSTEM_PROMPT
    assert '{"lines":[]}' in DEVICE_PARAMETER_TITLE_SYSTEM_PROMPT


@pytest.mark.parametrize(
    ("system_prompt", "root_shape", "empty_shape"),
    (
        (
            IDENTIFY_SYSTEM_PROMPT,
            '{"lines":[{"line_id":',
            '{"lines":[]}',
        ),
        (
            HEADER_SYSTEM_PROMPT,
            '{"verdict":"CONTAINS_PARAMETERS"}',
            '{"verdict":"UNKNOWN"}',
        ),
        (
            CROSS_REFERENCE_SYSTEM_PROMPT,
            '{"verdict":"HAS_REFERENCE"}',
            '{"verdict":"NO_REFERENCE"}',
        ),
        (
            TABLE_DEVICE_NAME_SYSTEM_PROMPT,
            '{"devices":[{"device_name":',
            '{"devices":[]}',
        ),
    ),
    ids=(
        "identify-lines",
        "assess-header",
        "assess-cross-reference",
        "extract-table-devices",
    ),
)
def test_each_prompt_explicitly_defines_root_object_contract(
    system_prompt: str,
    root_shape: str,
    empty_shape: str,
) -> None:
    """允许空结果的操作必须明确根对象及对应空结果边界。"""
    assert ROOT_OBJECT_REQUIREMENT in system_prompt
    assert ROOT_ARRAY_PROHIBITION in system_prompt
    assert root_shape in system_prompt
    assert empty_shape in system_prompt


@pytest.mark.parametrize(
    "system_prompt",
    (FACT_SYSTEM_PROMPT, TABLE_FACT_SYSTEM_PROMPT),
    ids=("segment-facts", "table-facts"),
)
def test_fact_prompts_require_nonempty_root_object_output(
    system_prompt: str,
) -> None:
    """事实证据域保证包含参数，提示词不得再允许模型返回空数组。"""
    assert ROOT_OBJECT_REQUIREMENT in system_prompt
    assert ROOT_ARRAY_PROHIBITION in system_prompt
    assert '{"facts":[{"kind":' in system_prompt
    assert "输入证据保证包含目标设备参数" in system_prompt
    assert "facts 不得为空" in system_prompt
    assert '{"facts":[]}' not in system_prompt


def test_keyword_device_prompt_contains_only_selected_cells() -> None:
    selected = TenderTableCell(
        cell_id="table:r1c0",
        row=1,
        column=0,
        text="设备名称：监护仪",
        source_ref=TenderSourceReference(
            block_id="table",
            source_pointer="/table",
            table_row=1,
            table_column=0,
        ),
        origin_cell_id="table:r1c0",
    )

    payload = json.loads(build_table_device_cell_prompt((selected,)))

    assert payload == {
        "control": {"operation": "identify_device_names_from_keyword_cells"},
        "cells": [["table:r1c0", "设备名称：监护仪"]],
    }
    assert "evidence_cells" not in payload
    assert "table_markdown" not in payload
    assert "输入 cell_id 原值" in TABLE_DEVICE_CELL_SYSTEM_PROMPT


@pytest.mark.parametrize(
    ("system_prompt", "source_id_example"),
    (
        (FACT_SYSTEM_PROMPT, '"source_ids":["输入 source_id 原值"]'),
        (TABLE_FACT_SYSTEM_PROMPT, '"source_ids":["输入 cell_id 原值"]'),
    ),
    ids=("segment-source", "table-cell-source"),
)
def test_fact_prompts_define_all_nullable_fields_and_source_id_contracts(
    system_prompt: str,
    source_id_example: str,
) -> None:
    """事实对象必须展示两种互斥形态，避免模型省略 Pydantic 要求校验的字段。"""
    required_fact_fragments = (
        '"kind":"KEY_VALUE"',
        '"key_text":"原文键"',
        '"value_text":"原文值"',
        '"statement_text":null',
        '"kind":"STATEMENT"',
        '"key_text":null',
        '"value_text":null',
        '"statement_text":"原文句子或子句"',
    )

    for fragment in (*required_fact_fragments, source_id_example):
        assert fragment in system_prompt


@pytest.mark.parametrize(
    "system_prompt",
    (FACT_SYSTEM_PROMPT, TABLE_FACT_SYSTEM_PROMPT),
    ids=("segment-facts", "table-device-facts"),
)
def test_fact_prompts_require_verbatim_contiguous_single_source_statements(
    system_prompt: str,
) -> None:
    """模型不得通过改标点、拼接或补充措辞把非原文内容伪装成事实。"""
    required_fidelity_rules = (
        "statement_text 必须逐字符复制",
        "恰好一个输入来源的 text 中连续出现的子串",
        "不得增加、删除或替换任何字符",
        "不得拼接不连续片段",
        "无法逐字提取时不要生成该事实",
    )

    for rule in required_fidelity_rules:
        assert rule in system_prompt


def test_table_fact_prompt_forbids_dropping_numbered_item_prefixes() -> None:
    """PDF 参数单元格中的条目编号也属于原文，模型不能只复制编号的一部分。"""
    required_numbered_item_rules = (
        "不得删除条目前导编号",
        "不得把“5.7”改成“.7”",
        "无法逐字复制时宁可不输出该事实",
    )

    for rule in required_numbered_item_rules:
        assert rule in TABLE_FACT_SYSTEM_PROMPT


@pytest.mark.parametrize(
    ("system_prompt", "evidence_path"),
    (
        (FACT_SYSTEM_PROMPT, "evidence_sources 数组元素的 text 值"),
        (TABLE_FACT_SYSTEM_PROMPT, "table_rows 中每个 [cell_id,text] 的 text 值"),
    ),
    ids=("segment-evidence", "table-evidence"),
)
def test_fact_prompts_isolate_evidence_text_from_control_metadata(
    system_prompt: str,
    evidence_path: str,
) -> None:
    """事实只能来自指定 text 域，不能从任务目标、JSON 键名或说明文字中抽取。"""
    assert f"唯一事实证据域是用户输入 JSON 的 {evidence_path}" in system_prompt
    assert "JSON 键名、ID、控制字段、系统说明和证据域外的值都不是事实证据" in system_prompt
    assert "只有同一文本逐字符存在于所引用证据时才允许输出" in system_prompt


@pytest.mark.parametrize(
    "system_prompt",
    (FACT_SYSTEM_PROMPT, TABLE_FACT_SYSTEM_PROMPT),
    ids=("segment-key-value", "table-key-value"),
)
def test_fact_prompts_only_allow_explicit_semantic_key_value_pairs(
    system_prompt: str,
) -> None:
    """没有明确字段和值边界的描述必须保持为原文陈述，不能复制整句充当键和值。"""
    required_key_value_rules = (
        "KEY_VALUE 仅用于原文存在明确键值关系",
        "key_text 是冒号左侧或字段单元格中的属性名",
        "value_text 是冒号右侧或对应值单元格中的属性值",
        "key_text 与 value_text 规范化后不得相同",
        "普通描述、功能要求或完整句子必须输出 STATEMENT",
        "key_text 和 value_text 都必须逐字符复制证据中的连续子串",
    )

    for rule in required_key_value_rules:
        assert rule in system_prompt


def test_fact_user_prompt_is_pure_json_with_separate_control_and_evidence() -> None:
    """目标设备名是控制元数据，不能与唯一证据 text 混在同一数据域。"""
    source = BidDevicePromptSource(
        source_id=SOURCE_ID,
        text=SOURCE_TEXT,
        source_ref=TenderSourceReference(
            block_id="docx-b000134",
            source_pointer="/word/document.xml/table[1]",
        ),
    )

    payload = json.loads(build_fact_prompt(TARGET_DEVICE_NAME, (source,)))

    assert payload == {
        "control": {"target_device_name": TARGET_DEVICE_NAME},
        "evidence_sources": [{"source_id": SOURCE_ID, "text": SOURCE_TEXT}],
    }


def test_table_fact_user_prompt_contains_each_cell_once_in_compact_rows() -> None:
    """表格事实只发送一份原文，二维位置和 cell_id 共同维持可审计来源。"""
    source_ref = TenderSourceReference(
        block_id="table-1",
        source_pointer="/word/document.xml/table[1]",
    )
    cell = TenderTableCell(
        cell_id="table-1:r0c0",
        row=0,
        column=0,
        text=SOURCE_TEXT,
        source_ref=source_ref,
        origin_cell_id="table-1:r0c0",
    )
    grid = TenderTableGrid(block_id="table-1", rows=((cell,),))

    payload = json.loads(build_table_fact_prompt(TARGET_DEVICE_NAME, grid))

    expected_control = {
        "operation": "extract_device_facts",
        "target_device_name": TARGET_DEVICE_NAME,
        "target_binding_confirmed": True,
    }
    assert payload == {
        "control": {
            **expected_control,
        },
        "table_rows": [[[cell.cell_id, SOURCE_TEXT]]],
    }
    compact_prompt = build_table_fact_prompt(TARGET_DEVICE_NAME, grid)
    legacy_prompt = json.dumps(
        {
            "control": expected_control,
            "table_markdown": f"| {SOURCE_TEXT} |\n| --- |",
            "evidence_cells": [
                {
                    "cell_id": cell.cell_id,
                    "row_index": cell.row,
                    "column_index": cell.column,
                    "text": cell.text,
                }
            ],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert compact_prompt.count(SOURCE_TEXT) == 1
    assert len(compact_prompt) < len(legacy_prompt)
    assert "evidence_cells" not in payload
    assert "table_markdown" not in payload


@pytest.mark.parametrize(
    "builder",
    (
        build_table_device_name_prompt,
        lambda grid: build_table_fact_prompt(TARGET_DEVICE_NAME, grid),
    ),
    ids=("device-names", "table-facts"),
)
def test_compact_table_prompts_reject_empty_grids(builder) -> None:
    """紧凑结构不能把非法空网格悄悄变成一次无证据远程请求。"""
    with pytest.raises(ValueError, match="empty table"):
        builder(TenderTableGrid(block_id="empty-table", rows=()))


def test_compact_table_rows_preserve_raw_special_characters() -> None:
    """JSON 表格证据不得像 Markdown 一样转义竖线或把换行改写成标签。"""
    source_ref = TenderSourceReference(
        block_id="table-special",
        source_pointer="/word/document.xml/table[2]",
    )
    raw_text = "接口 A|B\n精度≥99%"
    cell = TenderTableCell(
        cell_id="table-special:r0c0",
        row=0,
        column=0,
        text=raw_text,
        source_ref=source_ref,
        origin_cell_id="table-special:r0c0",
    )

    payload = json.loads(
        build_table_fact_prompt(
            TARGET_DEVICE_NAME,
            TenderTableGrid(block_id="table-special", rows=((cell,),)),
        )
    )

    assert payload["table_rows"] == [[[cell.cell_id, raw_text]]]


def test_header_prompt_contains_only_control_and_markdown() -> None:
    """表头判定只做三态判断，同一字段不得再通过证据数组重复发送。"""
    source_ref = TenderSourceReference(
        block_id="table-1",
        source_pointer="/word/document.xml/table[1]",
    )
    cell = TenderTableCell(
        cell_id="table-1:r0c0",
        row=0,
        column=0,
        text="设备技术参数",
        source_ref=source_ref,
        origin_cell_id="table-1:r0c0",
    )
    grid = TenderTableGrid(block_id="table-1", rows=((cell,),))

    payload = json.loads(build_header_prompt(grid))

    assert payload == {
        "control": {"operation": "assess_parameter_header"},
        "table_markdown": "| 设备技术参数 |\n| --- |",
    }


def test_pdf_prompt_collapses_repeated_visual_cells_in_compact_rows() -> None:
    """紧凑表格使用既有去重投影，同一视觉参数只占用一次 Prompt。"""
    parameter = "否允许进口：否具体技术(参数)要求机架孔径≥70cm"
    parameter_with_space = "否允许进口：否具体技术(参数)要 求机架孔径≥70cm"
    block = DocumentBlock(
        id="pdf-table",
        type=DocumentBlockType.TABLE,
        text=(
            "<table><tr><td colspan='2'>参数性质</td><td>序号</td>"
            f"<td>{parameter}</td><td>{parameter_with_space}</td><td>{parameter}</td>"
            "</tr><tr><td colspan='2'></td><td>1</td>"
            f"<td>{parameter}</td><td>{parameter_with_space}</td><td>{parameter}</td>"
            "</tr></table>"
        ),
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer="/15/table",
        ),
    )
    grid = TenderTableGridParser().parse(block)

    payload = json.loads(build_table_fact_prompt("螺旋CT", grid))

    assert payload["table_rows"] == [
        [
            ["pdf-table:r0c0", "参数性质"],
            ["pdf-table:r0c2", "序号"],
            ["pdf-table:r0c3", parameter],
        ],
        [
            ["pdf-table:r1c0", ""],
            ["pdf-table:r1c2", "1"],
            ["pdf-table:r1c3", parameter],
        ],
    ]
    assert "evidence_cells" not in payload
    assert "table_markdown" not in payload


def test_verdict_prompts_list_every_allowed_enum_value() -> None:
    """判定提示词显式枚举合法值，防止近义中文或未定义状态进入响应。"""
    for verdict in ("CONTAINS_PARAMETERS", "DOES_NOT_CONTAIN", "UNKNOWN"):
        assert verdict in HEADER_SYSTEM_PROMPT
    assert "已确认参数表的完整第二逻辑行" in CROSS_REFERENCE_SYSTEM_PROMPT
    for verdict in ("HAS_REFERENCE", "NO_REFERENCE"):
        assert verdict in CROSS_REFERENCE_SYSTEM_PROMPT
    assert "UNKNOWN" not in CROSS_REFERENCE_SYSTEM_PROMPT


def test_source_bearing_table_prompts_use_only_compact_rows() -> None:
    source_ref = TenderSourceReference(
        block_id="table-1",
        source_pointer="/word/document.xml/table[1]",
    )
    header = TenderTableCell(
        cell_id="table-1:r0c0",
        row=0,
        column=0,
        text="设备",
        source_ref=source_ref,
        origin_cell_id="table-1:r0c0",
    )
    device = TenderTableCell(
        cell_id="table-1:r1c0",
        row=1,
        column=0,
        text="监护仪",
        source_ref=source_ref,
        origin_cell_id="table-1:r1c0",
    )
    grid = TenderTableGrid(block_id="table-1", rows=((header,), (device,)))

    names_payload = json.loads(build_table_device_name_prompt(grid))
    facts_payload = json.loads(build_table_fact_prompt("监护仪", grid))

    assert names_payload["control"] == {"operation": "identify_device_names"}
    assert names_payload["table_rows"] == [
        [[header.cell_id, header.text]],
        [[device.cell_id, device.text]],
    ]
    assert facts_payload["control"] == {
        "operation": "extract_device_facts",
        "target_device_name": "监护仪",
        "target_binding_confirmed": True,
    }
    assert facts_payload["table_rows"] == names_payload["table_rows"]
    for payload in (names_payload, facts_payload):
        assert "evidence_cells" not in payload
        assert "table_markdown" not in payload
    assert "table_rows" in TABLE_DEVICE_NAME_SYSTEM_PROMPT
    assert "table_rows" in TABLE_FACT_SYSTEM_PROMPT


def test_cross_reference_prompt_keeps_markdown_without_evidence_cells() -> None:
    """二态交叉引用不返回来源 ID，不应发送重复证据数组。"""
    source_ref = TenderSourceReference(
        block_id="table-1",
        source_pointer="/word/document.xml/table[1]",
    )
    cell = TenderTableCell(
        cell_id="table-1:r1c0",
        row=1,
        column=0,
        text="详见第三章",
        source_ref=source_ref,
        origin_cell_id="table-1:r1c0",
    )

    payload = json.loads(build_cross_reference_prompt((cell,)))

    assert payload == {
        "control": {"operation": "detect_cross_reference"},
        "table_markdown": "| 详见第三章 |\n| --- |",
    }
    assert "evidence_cells" not in payload


def test_table_fact_prompt_does_not_require_the_bound_device_name_inside_table() -> None:
    """附表参数表的设备列可以为空，已确认的位置绑定不能被模型二次否决。"""
    assert "目标设备与当前表格切片的归属已经由程序确定" in TABLE_FACT_SYSTEM_PROMPT
    assert "设备名称单元格为空" in TABLE_FACT_SYSTEM_PROMPT
    assert "仍须提取" in TABLE_FACT_SYSTEM_PROMPT
