"""Deterministic Etsy listing flaw checks (ported from etsy-connector logic).

Runs in Python BEFORE Gemini so we only spend tokens on listings that
already have a structural flaw.

Functions:
    score_listing(title, tags=None, description="") -> (flaw_score, flaw_flags)
    - flaw_score: higher = more flaws (0 = clean)
    - flaw_flags: list of human-readable strings for logging/debugging

Checks:
  - Mobile front-loading: core keyword should appear in first 40 chars
  - Separator hygiene: too many | / , separators, or ALL CAPS words
  - Duplicate tags (case-insensitive)
  - Single-word tag ratio (> 50% single-word tags = weak)
  - Title/tag keyword overlap (title words vs tags)
  - Description length (< 150 chars = thin)
"""

from __future__ import annotations

import re


_CAPS_WORD = re.compile(r"\b[A-Z]{4,}\b")
_SEP_CHARS = re.compile(r"[|,]")


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2]


def score_listing(
    title: str,
    tags: list[str] | None = None,
    description: str = "",
) -> tuple[int, list[str]]:
    """Return (flaw_score, flaw_flags). Higher score = more flaws."""
    title = title or ""
    tags = tags or []
    description = description or ""
    flags: list[str] = []
    score = 0

    # 1. Title length
    if len(title) > 120:
        score += 2
        flags.append("title_too_long_120+")
    elif len(title) < 30:
        score += 1
        flags.append("title_too_short")

    # 2. Mobile front-loading: first 40 chars should contain meaningful words
    first40 = title[:40].strip()
    if len(_words(first40)) < 2:
        score += 1
        flags.append("weak_first_40_chars")

    # 3. Separator hygiene
    seps = len(_SEP_CHARS.findall(title))
    if seps >= 4:
        score += 2
        flags.append("too_many_separators")
    elif seps >= 2:
        score += 1
        flags.append("some_separators")

    # 4. ALL CAPS words
    caps = _CAPS_WORD.findall(title)
    if len(caps) >= 2:
        score += 1
        flags.append("all_caps_words")

    # 5. Duplicate tags
    if tags:
        lowered = [t.strip().lower() for t in tags if t and t.strip()]
        if len(lowered) != len(set(lowered)):
            score += 1
            flags.append("duplicate_tags")

        # 6. Single-word tag ratio
        single = sum(1 for t in lowered if len(t.split()) == 1)
        if lowered and (single / len(lowered)) > 0.5:
            score += 1
            flags.append("many_single_word_tags")

        # 7. Title/tag keyword overlap
        title_words = set(_words(title))
        tag_words = set()
        for t in lowered:
            tag_words.update(_words(t))
        if title_words and tag_words:
            overlap = len(title_words & tag_words) / max(1, len(title_words))
            if overlap < 0.25:
                score += 1
                flags.append("low_title_tag_overlap")
    else:
        # No tags at all is a flaw on its own (Etsy allows 13)
        score += 1
        flags.append("no_tags")

    # 8. Description length
    if len(description.strip()) < 150:
        score += 1
        flags.append("thin_description")

    return score, flags
