"""Find same-product Etsy listings and rank their visible demand signals."""

from __future__ import annotations

import re

from app.core.lead_source import EtsyListing, search_listings


_STOPWORDS = {
    "handmade", "custom", "personalized", "gift", "for", "the", "with", "and",
    "set", "of", "a", "an", "in", "on", "to", "by", "from", "your", "new",
    "print", "art", "wall", "decor", "digital", "download", "unframed",
}


def extract_keywords(title: str, n: int = 3) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", (title or "").lower())
    keywords: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if len(token) < 3 or token in _STOPWORDS or token in seen:
            continue
        keywords.append(token)
        seen.add(token)
    return keywords[:n]


def conversion_signal(
    favorites: int | None,
    in_carts: int | None,
    bought_last_24h: int | None,
    flaw_score: int | None,
) -> float:
    return (
        (bought_last_24h or 0) * 5
        + (in_carts or 0) * 2
        + (favorites or 0) * 0.5
        - (flaw_score or 0)
    )


async def find_benchmarks(
    listing: EtsyListing,
    client_listing_uuid: str,
    db,
) -> list[dict]:
    keywords = extract_keywords(listing.title)
    if len(keywords) < 2:
        return []

    candidates = search_listings(" ".join(keywords), max_items=48)
    matching = [
        candidate
        for candidate in candidates
        if candidate.listing_id != listing.listing_id
        and sum(keyword in candidate.title.lower() for keyword in keywords) >= 2
    ]
    benchmarks = [
        {
            "listing_id": client_listing_uuid,
            "benchmark_title": candidate.title,
            "benchmark_url": candidate.listing_url or None,
            "benchmark_shop": candidate.shop_name or None,
            "benchmark_price_cents": candidate.price_cents,
            "benchmark_favorites": candidate.favorites,
            "benchmark_in_carts": candidate.in_carts,
            "benchmark_bought_last_24h": candidate.bought_last_24h,
            "benchmark_score": conversion_signal(
                candidate.favorites,
                candidate.in_carts,
                candidate.bought_last_24h,
                flaw_score=0,
            ),
        }
        for candidate in matching
    ]
    benchmarks.sort(key=lambda benchmark: benchmark["benchmark_score"], reverse=True)
    benchmarks = benchmarks[:5]
    if benchmarks:
        db.table("listing_benchmarks").insert(benchmarks).execute()
    return benchmarks
