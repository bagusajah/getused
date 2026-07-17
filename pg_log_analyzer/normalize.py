"""Normalize error messages and SQL text so that structurally-identical
occurrences group together (literals stripped, whitespace collapsed)."""
from __future__ import annotations

import re

_SINGLE_QUOTED = re.compile(r"'(?:[^'\\]|\\.)*'")
_DOUBLE_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
_DOLLAR_QUOTED = re.compile(r"\$(\w*)\$.*?\$\1\$", re.DOTALL)
_HEX_NUMBER = re.compile(r"\b0x[0-9a-fA-F]+\b")
_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_NUMBER = re.compile(r"(?<![A-Za-z_])\d+(?:\.\d+)?\b")
_WHITESPACE = re.compile(r"\s+")


def normalize_message(text: str) -> str:
    """Strip literal values from a log message/query so that repeated
    occurrences of the same underlying error/query collapse to one key."""
    if not text:
        return text
    s = text
    s = _DOLLAR_QUOTED.sub("$?$", s)
    s = _SINGLE_QUOTED.sub("'?'", s)
    s = _DOUBLE_QUOTED.sub('"?"', s)
    s = _UUID.sub("<uuid>", s)
    s = _HEX_NUMBER.sub("0x?", s)
    s = _NUMBER.sub("N", s)
    s = _WHITESPACE.sub(" ", s).strip()
    return s


def truncate(text: str, limit: int = 300) -> str:
    if text and len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text or ""
