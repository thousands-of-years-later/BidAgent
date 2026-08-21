from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.bid_document_section_output_schemas import (
    UNKNOWN_SECTION_IDENTIFIER,
    BidDocumentSectionSelectionOutput,
)


def test_accepts_exact_identifier_or_unknown() -> None:
    selected = BidDocumentSectionSelectionOutput(section_identifier="第三章")
    unknown = BidDocumentSectionSelectionOutput(
        section_identifier=UNKNOWN_SECTION_IDENTIFIER
    )

    assert selected.section_identifier == "第三章"
    assert unknown.section_identifier == "UNKNOWN"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"section_identifier": ""},
        {"section_identifier": "第三章", "title": "招标内容与技术要求"},
        {"section_identifier": ["第三章", "第四章"]},
    ],
)
def test_rejects_missing_blank_extra_or_multiple_results(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        BidDocumentSectionSelectionOutput.model_validate(payload)

