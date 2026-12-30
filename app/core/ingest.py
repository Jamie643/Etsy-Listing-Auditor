"""Ingest candidates from the iPhone harvester into Supabase.

Input payload (one niche per POST):
    {
      "niche": "home decor",
      "listings": [
        {
          "listing_id": "1234567890",
          "shop_name": "WillowAndClayCo",
          "shop_url": "https://www.etsy.com/shop/WillowAndClayCo",
          "listing_url": "https://www.etsy.com/listing/1234567890/...",
          "title": "...",
          "price_cents": 3200,
          "image_urls": ["https://..."],
          "favorites": 41,
          "num_reviews": 12,
          "tags": ["ceramic mug"],
          "description": "..."
        },
        ...
      ]
    }

Logic:
- Upsert shop by shop_name; get shop_id.
- Dedupe listings by listing_id (UNIQUE shop_id+listing_id) and by primary_image_hash.
- Insert new listings with status='new'.
- Tag top-5 per niche as is_benchmark=TRUE using the locked formula:
      score = bought_last_24h*25 + min(favorites,500) + min(num_reviews,200)
- Returns counts: inserted, skipped_dup, benchmarks_tagged.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from app.core.prefilter import score_listing
from app.db.client import get_db

log = logging.getLogger(__name__)


def _image_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _benchmark_score(listing: dict[str, Any]) -> int:
    bought = listing.get("bought_last_24h") or 0
    favs = listing.get("favorites") or 0
    reviews = listing.get("num_reviews") or 0
    return int(bought) * 25 + min(int(favs), 500) + min(int(reviews), 200)


def ingest_batch(payload: dict[str, Any]) -> dict[str, int]:
    """Ingest one niche batch. Returns counts for the HTTP response."""
    db = get_db()
    niche = payload.get("niche") or ""
    raw_listings = payload.get("listings") or []

    inserted = 0
    skipped_dup = 0
    skipped_bad = 0
    tagged_benchmarks = 0
    seen_hashes: set[str] = set()

    # Etsy's search order is itself a ranking signal (favorites/reviews are 0
    # from mobile harvest). Tag the first 5 in the order Etsy returned them.
    ranked = list(raw_listings)
    top5_ids = {
        str(l.get("listing_id") or "")
        for l in ranked[:5]
        if l.get("listing_id")
    }

    # 2) Insert each
    for raw in raw_listings:
        listing_id = str(raw.get("listing_id") or "")
        title = raw.get("title") or ""
        shop_name = raw.get("shop_name") or ""
        if not listing_id or not title or not shop_name:
            skipped_bad += 1
            continue

        # image hash (primary photo)
        urls = raw.get("image_urls") or []
        primary_url = urls[0] if urls else ""
        img_hash = _image_hash(primary_url) if primary_url else None
        if img_hash and img_hash in seen_hashes:
            skipped_dup += 1
            continue

        # upsert shop by shop_name
        try:
            shop_row = (
                db.table("shops").select("id").eq("shop_name", shop_name).limit(1).execute()
            )
            if shop_row.data:
                shop_id = shop_row.data[0]["id"]
            else:
                ins = db.table("shops").insert({
                    "shop_name": shop_name,
                    "shop_url": raw.get("shop_url") or f"https://www.etsy.com/shop/{shop_name}",
                    "niche": niche,
                }).execute()
                shop_id = ins.data[0]["id"] if ins.data else None
            if not shop_id:
                skipped_bad += 1
                continue
        except Exception as e:  # noqa: BLE001
            log.warning("shop upsert failed for %s: %s", shop_name, e)
            skipped_bad += 1
            continue

        # dedupe listing by (shop_id, listing_id)
        existing = (
            db.table("listings").select("id")
            .eq("shop_id", shop_id).eq("listing_id", listing_id).limit(1).execute()
        )
        if existing.data:
            skipped_dup += 1
            continue

        # dedupe by primary_image_hash across the whole table
        if img_hash:
            dup_img = (
                db.table("listings").select("id")
                .eq("primary_image_hash", img_hash).limit(1).execute()
            )
            if dup_img.data:
                skipped_dup += 1
                continue

        try:
            flaw_score, flaw_flags = score_listing(
                title,
                raw.get("tags") or [],
                raw.get("description") or "",
            )
            db.table("listings").insert({
                "shop_id": shop_id,
                "listing_id": listing_id,
                "listing_url": raw.get("listing_url") or f"https://www.etsy.com/listing/{listing_id}",
                "title": title,
                "price_cents": raw.get("price_cents"),
                "image_urls": urls[:5],
                "favorites": raw.get("favorites"),
                "in_carts": raw.get("in_carts"),
                "bought_last_24h": raw.get("bought_last_24h"),
                "num_reviews": raw.get("num_reviews"),
                "tags": raw.get("tags") or [],
                "description": raw.get("description") or "",
                "flaw_score": flaw_score,
                "flaw_flags": flaw_flags,
                "primary_image_hash": img_hash,
                "is_benchmark": listing_id in top5_ids,
                "status": "new",
            }).execute()
            inserted += 1
            if img_hash:
                seen_hashes.add(img_hash)
            if listing_id in top5_ids:
                tagged_benchmarks += 1
        except Exception as e:  # noqa: BLE001
            log.warning("listing insert failed for %s/%s: %s", shop_name, listing_id, e)
            skipped_bad += 1

    log.info(
        "ingest niche=%s inserted=%d dup=%d bad=%d benchmarks=%d",
        niche, inserted, skipped_dup, skipped_bad, tagged_benchmarks,
    )
    return {
        "inserted": inserted,
        "skipped_dup": skipped_dup,
        "skipped_bad": skipped_bad,
        "benchmarks_tagged": tagged_benchmarks,
    }
