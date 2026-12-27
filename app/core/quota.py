"""Daily quota tracking + hard caps, backed by Postgres `quota_usage`.

Usage:
    from app.core.quota import check_and_increment, QuotaExceeded

    check_and_increment(db, "gemini_text", "audit")   # raises QuotaExceeded if at cap
    check_and_increment(db, "gemini_image", "mockup")
    check_and_increment(db, "apify", "discover")
"""

from __future__ import annotations

import logging
from datetime import date

from app.config import settings

log = logging.getLogger(__name__)


class QuotaExceeded(RuntimeError):
    """Raised when today's cap for a (provider, kind) is reached."""

    def __init__(self, provider: str, kind: str, cap: int):
        self.provider = provider
        self.kind = kind
        self.cap = cap
        super().__init__(f"Quota exceeded: {provider}/{kind} (cap {cap}/day)")


# provider -> daily cap. Keep these in config so they're easy to tune.
def _cap_for(provider: str) -> int:
    return {
        "gemini_text": settings.GEMINI_DAILY_CAP,
        "gemini_image": settings.MAX_DAILY_IMAGE_EDITS,
        "apify": settings.APIFY_DAILY_RUN_CAP,
    }.get(provider, 0)


def check_and_increment(db, provider: str, kind: str) -> int:
    """Increment today's counter for (provider, kind).

    Returns the new count. Raises QuotaExceeded *before* incrementing if the
    cap is already reached, so a capped call never hits the model.

    Uses an upsert on (day, provider, kind) — safe under the single-user
    Phase 1 workload.
    """
    cap = _cap_for(provider)
    today = date.today().isoformat()

    # Read current count (if any).
    row = (
        db.table("quota_usage")
        .select("calls")
        .eq("day", today)
        .eq("provider", provider)
        .eq("kind", kind)
        .execute()
    )
    current = row.data[0]["calls"] if row.data else 0

    if current >= cap:
        raise QuotaExceeded(provider, kind, cap)

    # Upsert: increment if exists, insert 1 if not.
    # Supabase's `.upsert` needs the full PK row, so we compute new count here.
    new_count = current + 1
    db.table("quota_usage").upsert(
        {"day": today, "provider": provider, "kind": kind, "calls": new_count},
        on_conflict="day,provider,kind",
    ).execute()

    log.debug("quota %s/%s -> %d/%d", provider, kind, new_count, cap)
    return new_count
