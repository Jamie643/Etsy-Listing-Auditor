"""Deterministic listing quality signals used before Gemini audits."""

from __future__ import annotations

import re


_CAPS_WORD = re.compile(r"\b[A-Z]{4,}\b")
_SEPARATOR = re.compile(r"[,|]")


def score_listing(
    title: str,
    tags: list[str],
    description: str,
) -> tuple[int, list[str]]:
    """Return a deterministic flaw score and the matching flag names."""
    title = title or ""
    tags = tags or []
    description = description or ""
    normalized_tags = [tag.strip().lower() for tag in tags if tag and tag.strip()]
    title_lower = title.lower()
    flags: list[str] = []
    score = 0

    if not any(tag in title[:40].lower() for tag in normalized_tags):
        score += 1
        flags.append("mobile_front_load")

    if len(_SEPARATOR.findall(title)) >= 3:
        score += 2
        flags.append("separator_spam")

    if len(_CAPS_WORD.findall(title)) >= 2:
        score += 2
        flags.append("caps_spam")

    if len(normalized_tags) != len(set(normalized_tags)):
        score += 1
        flags.append("duplicate_tags")

    if normalized_tags:
        single_word_ratio = sum(len(tag.split()) == 1 for tag in normalized_tags) / len(normalized_tags)
        if single_word_ratio > 0.5:
            score += 1
            flags.append("single_word_tags")

    if not any(tag in title_lower for tag in normalized_tags):
        score += 1
        flags.append("tag_title_mismatch")

    if len(description) < 150:
        score += 1
        flags.append("short_description")

    return score, flags
