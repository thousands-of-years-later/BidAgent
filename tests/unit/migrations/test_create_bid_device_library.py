from pathlib import Path


MIGRATION = (
    Path(__file__).parents[3]
    / "migrations"
    / "versions"
    / "20260822_24_create_bid_device_library.py"
)


def test_migration_creates_library_tables_constraints_and_backfill() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision: str = "20260822_24"' in source
    assert 'down_revision: str | Sequence[str] | None = "20260821_23"' in source
    assert '"bid_device_library_extractions"' in source
    assert '"bid_tender_devices"' in source
    assert '"bid_tender_device_facts"' in source
    assert "WAITING_FOR_SECTION" in source
    assert "NEEDS_HUMAN_REVIEW" in source
    assert "INSERT INTO bid_device_library_extractions" in source
    assert "TENDER_DOCUMENT" in source
    assert "ON CONFLICT" in source
    assert 'sa.Column("section_analysis_id"' not in source
    assert 'sa.Column("normalized_name"' not in source
    assert "uq_bid_device_library_section" not in source
    assert "ck_bid_tender_devices_normalized_name" not in source
