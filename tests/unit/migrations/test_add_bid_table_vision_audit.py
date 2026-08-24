from pathlib import Path


MIGRATION = (
    Path(__file__).parents[3]
    / "migrations"
    / "versions"
    / "20260824_25_add_bid_table_vision_audit.py"
)


def test_migration_adds_vision_model_and_failure_stage() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision: str = "20260824_25"' in source
    assert 'down_revision: str | Sequence[str] | None = "20260822_24"' in source
    assert '"vision_model_name"' in source
    assert "VISION" in source
    assert "ck_bid_device_library_failure_stage" in source
    assert "SET failure_stage = 'LLM'" in source
