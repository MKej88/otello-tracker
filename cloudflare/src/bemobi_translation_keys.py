"""Shared object-key contract for news links and translation storage."""

import re

_SAFE_KEY = re.compile(r"^translated/bemobi/[0-9a-f]{64}/bemobi-norsk\.pdf$")


def translated_object_key(content_hash: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", content_hash):
        raise ValueError("Ugyldig innholdshash")
    return f"translated/bemobi/{content_hash}/bemobi-norsk.pdf"


def is_safe_translated_key(key: str) -> bool:
    return _SAFE_KEY.fullmatch(key) is not None
