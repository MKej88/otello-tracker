"""Shared object-key contract for news links and translation storage."""

import re

_SAFE_KEY = re.compile(r"^translated/bemobi/[0-9a-f]{64}/bemobi-norsk(?:-pct-v1)?\.pdf$")


def translated_object_key(content_hash: str, *, percent_revision: bool = False) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", content_hash):
        raise ValueError("Ugyldig innholdshash")
    suffix = "-pct-v1" if percent_revision else ""
    return f"translated/bemobi/{content_hash}/bemobi-norsk{suffix}.pdf"


def is_safe_translated_key(key: str) -> bool:
    return _SAFE_KEY.fullmatch(key) is not None


def matches_original(key: str, digest: str) -> bool:
    return is_safe_translated_key(key) and key.split("/")[2] == digest
