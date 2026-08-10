from __future__ import annotations

from pathlib import Path

import pytest

from app.infrastructure.tokenization.qwen3_token_counter import Qwen3TokenCounter


PROJECT_ROOT = Path(__file__).resolve().parents[4]
TOKENIZER_PATH = (
    PROJECT_ROOT
    / "vendor"
    / "tokenizers"
    / "qwen3-embedding-0.6b"
    / "tokenizer.json"
)
TOKENIZER_SHA256 = "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a"


def test_qwen3_counter_loads_pinned_local_asset_without_special_tokens() -> None:
    counter = Qwen3TokenCounter(
        tokenizer_path=TOKENIZER_PATH,
        expected_sha256=TOKENIZER_SHA256,
    )

    assert counter.count("") == 0
    assert counter.count("标题路径：产品概述\n正文：\n支持十二导联。") > 0


def test_qwen3_counter_rejects_untrusted_or_missing_asset(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="digest"):
        Qwen3TokenCounter(
            tokenizer_path=TOKENIZER_PATH,
            expected_sha256="0" * 64,
        )

    with pytest.raises(ValueError, match="exist"):
        Qwen3TokenCounter(
            tokenizer_path=tmp_path / "missing.json",
            expected_sha256=TOKENIZER_SHA256,
        )
