from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.bid_device_library_output_schemas import (
    AtomicFactOutput,
    CrossReferenceVerdict,
    DeviceLineIdentificationOutput,
    DeviceLineResult,
    TableCrossReferenceOutput,
    TableDeviceNameExtractionOutput,
    TableDeviceNameOutput,
    TableHeaderAssessmentOutput,
    TableParameterVerdict,
    TableDeviceCellIdentificationOutput,
    TableDeviceCellResult,
)
from app.domain.bid_device_library import BidDeviceFactKind


def test_line_output_rejects_duplicate_line_ids_and_blank_names() -> None:
    with pytest.raises(ValidationError):
        DeviceLineIdentificationOutput(
            lines=(
                DeviceLineResult(line_id="a", device_names=("监护仪",)),
                DeviceLineResult(line_id="a", device_names=()),
            )
        )
    with pytest.raises(ValidationError):
        DeviceLineResult(line_id="a", device_names=("",))


def test_fact_output_enforces_kv_or_statement_shape() -> None:
    assert AtomicFactOutput(
        kind=BidDeviceFactKind.KEY_VALUE,
        key_text="采样率",
        value_text="1000 Hz",
        source_ids=("b:r1c0", "b:r1c1"),
    ).statement_text is None
    with pytest.raises(ValidationError):
        AtomicFactOutput(
            kind=BidDeviceFactKind.STATEMENT,
            key_text="用途",
            statement_text="用于监护。",
            source_ids=("line-1",),
        )


@pytest.mark.parametrize(
    ("key_text", "value_text"),
    (
        ("独立的灌流系统≥ 2套", "独立的灌流系统≥ 2套"),
        ("可以恒压冲洗内镜腔道", "可以 恒压冲洗内镜腔道"),
        ("ＡＢＣ参数", "abc参数"),
    ),
    ids=("identical", "whitespace-only-difference", "nfkc-case-difference"),
)
def test_key_value_rejects_semantically_equivalent_key_and_value(
    key_text: str,
    value_text: str,
) -> None:
    """模型不能通过复制整句或只改格式来满足 KEY_VALUE 的两个必填字段。"""
    with pytest.raises(ValidationError, match="semantically distinct"):
        AtomicFactOutput(
            kind=BidDeviceFactKind.KEY_VALUE,
            key_text=key_text,
            value_text=value_text,
            source_ids=("docx-b000134:table",),
        )


def test_header_output_requires_only_verdict_and_forbids_evidence_fields() -> None:
    output = TableHeaderAssessmentOutput(
        verdict=TableParameterVerdict.CONTAINS_PARAMETERS,
    )
    assert output.model_dump(mode="json") == {
        "verdict": TableParameterVerdict.CONTAINS_PARAMETERS.value
    }

    with pytest.raises(ValidationError, match="extra_forbidden"):
        TableHeaderAssessmentOutput.model_validate(
            {
                "verdict": TableParameterVerdict.CONTAINS_PARAMETERS.value,
                "evidence_cell_ids": ["table:r0c1"],
            }
        )


@pytest.mark.parametrize(
    "verdict",
    (CrossReferenceVerdict.HAS_REFERENCE, CrossReferenceVerdict.NO_REFERENCE),
)
def test_cross_reference_output_accepts_only_binary_verdicts(
    verdict: CrossReferenceVerdict,
) -> None:
    """交叉引用判断必须二选一，不能再把不确定状态带入业务编排。"""
    output = TableCrossReferenceOutput(verdict=verdict)

    assert output.model_dump(mode="json") == {"verdict": verdict.value}

    with pytest.raises(ValidationError):
        TableCrossReferenceOutput.model_validate({"verdict": "UNKNOWN"})


def test_table_device_name_output_requires_unique_rows_and_source_cells() -> None:
    output = TableDeviceNameExtractionOutput(
        devices=(
            TableDeviceNameOutput(
                device_name="监护仪",
                row_index=2,
                source_cell_ids=("table:r2c0",),
            ),
        )
    )
    assert output.devices[0].row_index == 2

    with pytest.raises(ValidationError, match="device rows must be distinct"):
        TableDeviceNameExtractionOutput(
            devices=(
                TableDeviceNameOutput(
                    device_name="监护仪",
                    row_index=2,
                    source_cell_ids=("table:r2c0",),
                ),
                TableDeviceNameOutput(
                    device_name="除颤仪",
                    row_index=2,
                    source_cell_ids=("table:r2c1",),
                ),
            )
        )


def test_keyword_cell_output_requires_unique_input_cells() -> None:
    output = TableDeviceCellIdentificationOutput(
        cells=(
            TableDeviceCellResult(
                cell_id="table:r1c0",
                device_names=("监护仪",),
            ),
        )
    )
    assert output.cells[0].device_names == ("监护仪",)

    with pytest.raises(ValidationError, match="cell ids must be distinct"):
        TableDeviceCellIdentificationOutput(
            cells=(
                TableDeviceCellResult(cell_id="table:r1c0"),
                TableDeviceCellResult(cell_id="table:r1c0"),
            )
        )
