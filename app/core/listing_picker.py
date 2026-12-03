"""Choose which listing to audit for a shop.

The rule (approved by operator):
1. Rank listings by favourites (or cart adds if favourites missing).
2. Skip the top listing entirely — that's the shop's winner.
3. Pick from the middle: some traction, clearly behind the best.
4. Prefer listings with a visible flaw we can diagnose.

Visible flaw signals:
- Title is keyword-stuffed (comma count high, > 120 chars)
- Fewer than 5 photos (Etsy recommends 10)
- Product likely small in frame (we can't detect this from metadata alone —
  the audit prompt handles that by looking at the photo)
"""

from __future__ import annotations

import logging

from app.core.lead_source import EtsyListing

log = logging.getLogger(__name__)


def _title_flaw_score(title: str) -> int:
    """Higher = more likely to be keyword-stuffed."""
    score = 0
    if len(title) > 120:
        score += 2
    comma_count = title.count(",") + title.count("|")
    if comma_count >= 3:
        score += 2
    elif comma_count >= 1:
        score += 1
    # ALL CAPS words are a sign of keyword stuffing
    caps_words = sum(1 for w in title.split() if w.isupper() and len(w) > 3)
    if caps_words >= 2:
        score += 1
    return score


def pick_underperformer(listings: list[EtsyListing]) -> EtsyListing | None:
    """Pick a mid-performer with a visible flaw. Returns None if no good candidate."""
    if len(listings) < 3:
        log.info("Shop has only %d listings — too few to pick a mid-performer", len(listings))
        return None

    # Rank by favourites (fall back to cart adds, then 0)
    def rank_key(l: EtsyListing) -> int:
        return l.favorites or l.in_carts or 0

    ranked = sorted(listings, key=rank_key, reverse=True)

    # Skip the top listing — that's the winner
    candidates = ranked[1:]

    # Pick from the middle third of what's left
    mid_start = len(candidates) // 3
    mid_end = (len(candidates) * 2) // 3
    mid_slice = candidates[mid_start:mid_end] or candidates

    # Score each by visible flaw; pick the highest
    scored = [(l, _title_flaw_score(l.title)) for l in mid_slice]
    scored.sort(key=lambda pair: pair[1], reverse=True)

    if not scored:
        return None

    winner = scored[0][0]
    log.info(
        "Picked listing '%s' (favorites=%s, flaw_score=%d) from %d candidates",
        winner.title[:50], winner.favorites, scored[0][1], len(listings),
    )
    return winner
