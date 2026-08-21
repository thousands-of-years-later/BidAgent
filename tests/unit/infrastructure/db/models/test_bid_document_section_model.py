from __future__ import annotations

from app.infrastructure.db.models.bid_document_section import (
    BidDocumentSectionAnalysisModel,
)


def test_section_analysis_model_enforces_unique_document_and_result_status() -> None:
    table = BidDocumentSectionAnalysisModel.__table__
    constraint_texts = tuple(
        str(item.sqltext) for item in table.constraints if hasattr(item, "sqltext")
    )

    assert table.c.candidates.nullable is False
    assert table.c.selected_section_identifier.nullable is True
    assert any(
        "status = 'COMPLETED'" in text
        and "selected_section_identifier IS NOT NULL" in text
        for text in constraint_texts
    )
    assert any(
        item.name == "uq_bid_document_section_analysis_document"
        for item in table.constraints
    )
    assert any(
        item.name == "ix_bid_document_section_analysis_claim"
        for item in table.indexes
    )

