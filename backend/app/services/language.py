"""Language of a contract clause: English or Indonesian.

The review output (assessment, issues and suggestions, proposed amendment)
follows the language of the clause under review. Detection is a word count over
common function words, so it needs no network call and is deterministic. Text
after the contract-context marker (outline of other Pasal, appended for the
judge) is ignored. Anything not clearly English is treated as Indonesian, the
default language of the application.
"""

from __future__ import annotations

import re

LANG_ID = "id"
LANG_EN = "en"

# Marker after which the judge input carries the contract outline, not the clause.
_CONTEXT_MARKER = "=== KONTEKS KONTRAK"

_WORD_RE = re.compile(r"[a-z]+")

_EN_WORDS = frozenset(
    "the and of to shall be by with any this that is are for or from which will "
    "may such its their than been has have not under herein hereby thereof party "
    "parties agreement seller buyer".split()
)
_ID_WORDS = frozenset(
    "yang dan dengan untuk dalam ini itu pihak tersebut atas oleh dari pada akan "
    "wajib adalah atau sebagai tidak perjanjian kepada setiap bahwa apabila jika "
    "dapat telah harus berdasarkan sesuai".split()
)

#: Minimum English function words before a text is called English.
_MIN_EN_HITS = 3


def clause_language(text: str | None) -> str:
    """``"en"`` when ``text`` is clearly English, else ``"id"``.

    Counts English and Indonesian function words in the clause's own text (the
    part before the contract-context marker). English needs at least
    :data:`_MIN_EN_HITS` hits and twice as many hits as Indonesian, so a
    bilingual or mostly Indonesian clause stays Indonesian.
    """
    if not text:
        return LANG_ID
    own = text.split(_CONTEXT_MARKER, 1)[0].lower()
    en = id_ = 0
    for word in _WORD_RE.findall(own):
        if word in _EN_WORDS:
            en += 1
        elif word in _ID_WORDS:
            id_ += 1
    return LANG_EN if en >= _MIN_EN_HITS and en >= 2 * id_ else LANG_ID


__all__ = ["LANG_EN", "LANG_ID", "clause_language"]
