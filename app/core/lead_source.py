"""Apify Etsy shop scraper wrapper.

Actor: epicscrapers/etsy-shop-scraper
Returns exact inCartCount per listing, plus shop-level total sales.
Priced from $2.00 / 1,000 results.
"""

from __future__ import annotations

import logging
from typing import Any

from apify_client import ApifyClient

from app.config import settings

log = logging.getLogger(__name__)

ACTOR_ID = "epicscrapers/etsy-shop-scraper"


class EtsyShop(BaseModel):
    shop_name: str
    shop_url: str
    total_sales: int | None = None
    listing_count: int | None = None
    niche: str | None = None


class EtsyListing(BaseModel):
    shop_name: str
    listing_id: str
    listing_url: str
    title: str
    price_cents: int | None = None
    image_urls: list[str] = []
    favorites: int | None = None
    in_carts: int | None = None
    bought_last_24h: int | None = None


def _client() -> ApifyClient:
    if not settings.APIFY_API_TOKEN:
        raise RuntimeError("APIFY_API_TOKEN not set")
    return ApifyClient(settings.APIFY_API_TOKEN)


def fetch_shops(niches: list[str], max_shops_per_niche: int = 15) -> list[EtsyShop]:
    """Discover shops in the given niches.

    NOTE: epicscrapers/etsy-shop-scraper needs known shop URLs/names.
    For discovery by keyword, we first need a shop-discovery actor.
    For now, this returns an empty list and logs a warning —
    the discovery actor wiring is Batch 4b.
    """
    log.warning(
        "Shop discovery by keyword not yet wired. "
        "Provide shop names/URLs directly, or add a discovery actor in Batch 4b."
    )
    return []


def fetch_listings_for_shop(shop_url_or_name: str) -> list[EtsyListing]:
    """Pull all listings for a single shop.

    Returns listings with inCartCount, favorites, image URLs, title, price.
    """
    client = _client()
    run_input = {
        "shops": [shop_url_or_name],
        "mode": "listings",
        "maxResultsPerShop": 200,
    }

    log.info("Fetching listings for %s", shop_url_or_name)
    run = client.actor(ACTOR_ID).call(run_input=run_input)
    if not run or not run.get("defaultDatasetId"):
        log.error("Apify run failed for %s", shop_url_or_name)
        return []

    items = list(client.dataset(run["defaultDatasetId"]).iterate_items())
    log.info("Got %d listings for %s", len(items), shop_url_or_name)

    listings: list[EtsyListing] = []
    for item in items:
        # Normalize the fields we care about. Field names vary slightly
        # across actor versions — this handles the common ones.
        title = item.get("title") or item.get("listingTitle") or ""
        if not title:
            continue

        # Image URLs: actor returns either images (array) or imageUrl
        images = item.get("images") or []
        if not images and item.get("imageUrl"):
            images = [item["imageUrl"]]
        # Cap at 5 photos — Gemini sees all of them, but 5 is plenty
        image_urls = [u for u in images if isinstance(u, str)][:5]

        listings.append(EtsyListing(
            shop_name=item.get("shopName") or item.get("shop_name") or "",
            listing_id=str(item.get("listingId") or item.get("id") or ""),
            listing_url=item.get("url") or item.get("listingUrl") or "",
            title=title,
            price_cents=int(item["price"]) if item.get("price") else None,
            image_urls=image_urls,
            favorites=item.get("favorites") or item.get("numFavorers"),
            in_carts=item.get("inCartCount") or item.get("inCarts"),
            bought_last_24h=item.get("boughtLast24h"),
        ))

    return listings


from pydantic import BaseModel  # moved to bottom to keep imports tidy at top
