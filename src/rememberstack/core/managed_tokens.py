"""The offline D123 processed-input token definition."""

import base64
from collections.abc import Iterable
from functools import cache
import gzip
import hashlib
from importlib.metadata import version
from pathlib import Path
import re
from typing import Final

from tiktoken import Encoding

TOKENIZER_VERSION: Final = "tiktoken-0.12.0:o200k_base"
NORMALIZER_VERSION: Final = "unicode-16-white-space-v1"
ENCODER_SHA256: Final = (
    "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
)
_WHITE_SPACE = re.compile(
    r"[\u0009-\u000d\u0020\u0085\u00a0\u1680\u2000-\u200a"
    r"\u2028\u2029\u202f\u205f\u3000]+"
)

# The o200k_base split pattern from tiktoken 0.12.0 (MIT, see data/).
_PATTERN = "|".join(
    (
        r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]*"
        r"[\p{Ll}\p{Lm}\p{Lo}\p{M}]+(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
        r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]+"
        r"[\p{Ll}\p{Lm}\p{Lo}\p{M}]*(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
        r"\p{N}{1,3}",
        r" ?[^\s\p{L}\p{N}]+[\r\n/]*",
        r"\s*[\r\n]+",
        r"\s+(?!\S)",
        r"\s+",
    )
)


@cache
def _encoding() -> Encoding:
    if version("tiktoken") != "0.12.0":
        raise RuntimeError("D123 requires tiktoken 0.12.0")
    path = Path(__file__).with_name("data") / "o200k_base.tiktoken.gz"
    payload = gzip.decompress(path.read_bytes())
    if hashlib.sha256(payload).hexdigest() != ENCODER_SHA256:
        raise RuntimeError("bundled D123 encoder has the wrong digest")
    ranks = {}
    for line in payload.splitlines():
        token, rank = line.split()
        ranks[base64.b64decode(token)] = int(rank)
    return Encoding(
        name="o200k_base",
        pat_str=_PATTERN,
        mergeable_ranks=ranks,
        special_tokens={"<|endoftext|>": 199999, "<|endofprompt|>": 200018},
    )


def normalize_token_input(*, sections: Iterable[str]) -> str:
    """Normalize complete converter-ordered sections with Unicode 16 White_Space."""
    normalized = _WHITE_SPACE.sub(" ", "\n".join(sections)).strip(" ")
    normalized.encode("utf-8", errors="strict")
    return normalized


def processed_input_tokens(*, sections: Iterable[str]) -> int:
    """Count the full normalized input in one pass, treating markers literally."""
    return len(_encoding().encode_ordinary(normalize_token_input(sections=sections)))
