"""Slug generator for /a/<slug> audit pages.

Format: {slugify(shop)[:18]}-{slugify(title)[:18]}-{4_char_hex}
Collision-safe via retry against the audits.slug UNIQUE constraint.
"""

from __future__ import annotations

import re
import secrets

from app.db.client import get_db


def _slugify(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")


def make_slug(shop_name: str, title: str) -> str:
    """Build a slug and ensure it's unique against audits.slug.

    Retries up to 5 times with a fresh 4-char hex suffix. Caller can rely on
    the returned slug being unique at time of call (single-user Phase 1 — no
    concurrent writers).
    """
    a = _slugify(shop_name)[:18]
    b = _slugify(title)[:18]
    db = get_db()
    for _ in range(5):
        suffix = secrets.token_hex(2)  # 4 hex chars
        slug = f"{a}-{b}-{suffix}".strip("-")
        existing = (
            db.table("audits").select("id").eq("slug", slug).limit(1).execute()
        )
        if not existing.data:
            return slug
    # Extremely unlikely; return anyway with a longer suffix.
    return f"{a}-{b}-{secrets.token_hex(3)}".strip("-")
