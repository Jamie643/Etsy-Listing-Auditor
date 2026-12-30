"""Apify Etsy scrapers — discovery + enrichment.

Discovery: epicscrapers/etsy-scraper (keyword search, returns shop names + listings)
Enrichment: epicscrapers/etsy-shop-scraper (known shop URLs, returns cart counts + favorites)
"""

from __future__ import annotations

import logging
from pydantic import BaseModel

from apify_client import ApifyClient

from app.config import settings
from app.core.quota import QuotaExceeded, check_and_increment
from app.db.client import get_db

log = logging.getLogger(__name__)

DISCOVERY_ACTOR = "epicscrapers/etsy-scraper"
ENRICH_ACTOR = "epicscrapers/etsy-shop-scraper"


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
    flaw_score: int = 0


def _client() -> ApifyClient:
    if not settings.APIFY_API_TOKEN:
        raise RuntimeError("APIFY_API_TOKEN not set")
    return ApifyClient(settings.APIFY_API_TOKEN)


def discover_shops(niche: str, max_listings: int = 100) -> list[EtsyShop]:
    """Search Etsy by keyword, return unique shops found in the results.

    The discovery actor returns listings, not shops. We group by shop_name
    and return one EtsyShop per unique shop.
    """
    client = _client()
    run_input = {
        "queries": [niche],
        "maxItems": max_listings,
    }

    log.info("Discovering shops for niche: %s", niche)
    check_and_increment(get_db(), "apify")
    run = client.actor(DISCOVERY_ACTOR).call(run_input=run_input)
    if not run or not run.get("defaultDatasetId"):
        log.error("Discovery run failed for niche: %s", niche)
        return []

    items = list(client.dataset(run["defaultDatasetId"]).iterate_items())
    log.info("Discovery returned %d listings for %s", len(items), niche)

    # Group by shop name
    shops: dict[str, EtsyShop] = {}
    for item in items:
        shop_name = item.get("shopName") or item.get("shop_name") or ""
        shop_url = item.get("shopUrl") or item.get("shop_url") or ""
        if not shop_name:
            continue
        if shop_name not in shops:
            shops[shop_name] = EtsyShop(
                shop_name=shop_name,
                shop_url=shop_url or f"https://www.etsy.com/shop/{shop_name}",
                niche=niche,
            )

    log.info("Discovered %d unique shops for %s", len(shops), niche)
    return list(shops.values())


def enrich_shop(shop: EtsyShop, max_listings: int = 200) -> EtsyShop:
    """Pull shop profile data (total sales, listing count) via the shop scraper.

    Returns the same EtsyShop with sales and listing_count populated.
    """
    client = _client()
    run_input = {
        "shops": [shop.shop_url],
        "mode": "profiles",
    }

    try:
        check_and_increment(get_db(), "apify")
        run = client.actor(ENRICH_ACTOR).call(run_input=run_input)
        if not run or not run.get("defaultDatasetId"):
            log.warning("Enrich failed for %s", shop.shop_name)
            return shop

        items = list(client.dataset(run["defaultDatasetId"]).iterate_items())
        if items:
            profile = items[0]
            shop.total_sales = profile.get("soldCount") or profile.get("totalSales")
            shop.listing_count = profile.get("numberOfListings") or profile.get("listingCount")
    except QuotaExceeded:
        raise
    except Exception as e:
        log.warning("Enrich error for %s: %s", shop.shop_name, e)

    return shop


def fetch_listings_for_shop(shop: EtsyShop, max_listings: int = 200) -> list[EtsyListing]:
    """Pull all listings for a single shop with cart counts, favorites, images."""
    client = _client()
    run_input = {
        "shops": [shop.shop_url],
        "mode": "listings",
        "maxResultsPerShop": max_listings,
    }

    log.info("Fetching listings for %s", shop.shop_name)
    try:
        check_and_increment(get_db(), "apify")
        run = client.actor(ENRICH_ACTOR).call(run_input=run_input)
        if not run or not run.get("defaultDatasetId"):
            log.error("Listings fetch failed for %s", shop.shop_name)
            return []
    except QuotaExceeded:
        raise
    except Exception as e:
        log.error("Listings fetch error for %s: %s", shop.shop_name, e)
        return []

    items = list(client.dataset(run["defaultDatasetId"]).iterate_items())
    log.info("Got %d listings for %s", len(items), shop.shop_name)

    return _parse_listing_items(items, shop_name=shop.shop_name)


def _parse_listing_items(items: list[dict], shop_name: str) -> list[EtsyListing]:
    listings: list[EtsyListing] = []
    for item in items:
        title = item.get("title") or item.get("listingTitle") or ""
        if not title:
            continue

        images = item.get("images") or []
        if not images and item.get("imageUrl"):
            images = [item["imageUrl"]]
        image_urls = [u for u in images if isinstance(u, str)][:5]

        listings.append(EtsyListing(
            shop_name=shop_name,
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


def search_listings(query: str, max_items: int = 48) -> list[EtsyListing]:
    """Search Etsy listings by keyword using the discovery actor."""
    client = _client()
    run_input = {"queries": [query], "maxItems": max_items}
    check_and_increment(get_db(), "apify")
    run = client.actor(DISCOVERY_ACTOR).call(run_input=run_input)
    if not run or not run.get("defaultDatasetId"):
        log.error("Listing search failed for query: %s", query)
        return []
    items = list(client.dataset(run["defaultDatasetId"]).iterate_items())
    return _parse_listing_items(items, shop_name="")
