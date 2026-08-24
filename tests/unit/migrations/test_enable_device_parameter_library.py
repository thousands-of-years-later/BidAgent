from pathlib import Path


MIGRATION = (
    Path(__file__).parents[3]
    / "migrations"
    / "versions"
    / "20260824_26_enable_device_parameter_library.py"
)


def test_migration_enables_device_parameter_library_tasks_and_parse_audit() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision: str = "20260824_26"' in source
    assert 'down_revision: str | Sequence[str] | None = "20260824_25"' in source
    assert "QUEUED" in source
    assert "PARSER" in source
    assert "middle_json_object_key" in source
    assert "content_list_object_key" in source
    assert "document_ir_object_key" in source
    assert "DEVICE_PARAMETER_DOCUMENT" in source
    assert "ON CONFLICT (document_id) DO NOTHING" in source
