from __future__ import annotations

import hashlib
from pathlib import Path

from tokenizers import Tokenizer

from app.shared.constants import SHA256_HEX_DIGEST_LENGTH


FILE_HASH_CHUNK_SIZE_BYTES = 1024 * 1024


class Qwen3TokenCounter:
    """只加载经过 SHA-256 校验的本地 Qwen3 tokenizer，不允许网络回退。"""

    def __init__(self, *, tokenizer_path: Path, expected_sha256: str) -> None:
        self._tokenizer_path = tokenizer_path.resolve()
        normalized_digest = expected_sha256.strip().lower()
        if len(normalized_digest) != SHA256_HEX_DIGEST_LENGTH:
            raise ValueError("tokenizer expected digest must be a SHA-256 value")
        if not self._tokenizer_path.is_file():
            raise ValueError("tokenizer asset does not exist")
        actual_digest = self._calculate_file_hash(self._tokenizer_path)
        if actual_digest != normalized_digest:
            raise ValueError("tokenizer asset digest does not match pinned digest")
        try:
            self._tokenizer = Tokenizer.from_file(str(self._tokenizer_path))
        except Exception as error:
            # 第三方解析异常可能携带本地路径或文件片段，对上只暴露稳定错误。
            raise ValueError("tokenizer asset is invalid") from error

    def count(self, text: str) -> int:
        """计算原始分块文本 token 数，不添加 BOS、EOS 等特殊 token。"""
        if not text:
            return 0
        try:
            return len(self._tokenizer.encode(text, add_special_tokens=False).ids)
        except Exception as error:
            raise RuntimeError("tokenizer could not encode product chunk") from error

    @staticmethod
    def _calculate_file_hash(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while content := stream.read(FILE_HASH_CHUNK_SIZE_BYTES):
                digest.update(content)
        return digest.hexdigest()
