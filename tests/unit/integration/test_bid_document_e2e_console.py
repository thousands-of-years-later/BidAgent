from __future__ import annotations

from tests.integration.test_bid_document_parsing_persistence_e2e import (
    _console_safe_text,
)


def test_console_safe_text_escapes_only_characters_unsupported_by_console() -> None:
    """诊断控制台编码能力不能影响已经通过校验的设备事实。"""
    assert _console_safe_text("面积10m²", "ascii") == "\\u9762\\u79ef10m\\xb2"
    assert _console_safe_text("面积10m²", "utf-8") == "面积10m²"
