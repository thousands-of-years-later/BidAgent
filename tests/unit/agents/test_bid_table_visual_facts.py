from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.bid_table_vision_output_schemas import VisionTableParameterOutput


def test_visual_parameter_contract_keeps_literal_source_evidence() -> None:
    output = VisionTableParameterOutput.model_validate(
        {
            "devices": [
                {
                    "device_name": "监护仪",
                    "facts": [
                        {
                            "kind": "KEY_VALUE",
                            "key_text": "心率范围",
                            "value_text": "30～300 次/分",
                            "source_block_id": "table-1",
                            "rendered_page_number": 2,
                            "evidence_text": "心率范围 30～300 次/分",
                        }
                    ],
                }
            ]
        }
    )

    assert output.devices[0].facts[0].rendered_page_number == 2


@pytest.mark.parametrize(
    "change",
    [
        {"value_text": "不存在的数值"},
        {"source_block_id": ""},
        {"rendered_page_number": 0},
        {"statement_text": "额外陈述"},
    ],
)
def test_visual_parameter_contract_rejects_untraceable_or_invalid_fact(change) -> None:
    fact = {
        "kind": "KEY_VALUE",
        "key_text": "心率范围",
        "value_text": "30～300 次/分",
        "source_block_id": "table-1",
        "rendered_page_number": 1,
        "evidence_text": "心率范围 30～300 次/分",
    }
    fact.update(change)

    with pytest.raises(ValidationError):
        VisionTableParameterOutput.model_validate(
            {"devices": [{"device_name": "监护仪", "facts": [fact]}]}
        )
