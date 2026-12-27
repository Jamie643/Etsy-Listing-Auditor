"""Etsy Open API v3 — discovery + enrichment (official, no scraping).

Docs: https://developers.etsy.com/documentation/

Auth: every request needs header `x-api-key: {keystring}:{shared_secret}`
      stored in settings.ETSY_API_KEY.

Endpoints used:
  GET /v3/application/listings/active?keywords={niche}&limit=100
      -> discovery: returns listings; we group by shop_id and return EtsyShop objects
  GET /v3/application/shops/{shop_id}
      -> enrich: total_sales, listing_count, shop_name
  GET /v3/application/shops/{shop_id}/listings?state=active&limit=200
      -> listings for one shop (title, price, tags, description, favorites, images)
  GET /v3/application/listings/{listing_id}/images
      -> image URLs for a listing (called per listing only when image_urls empty)

Selected when settings.LEAD_SOURCE == "etsy_api".
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from app.config import settings
from app.core.sources.apify import EtsyShop, EtsyListing

log = logging.getLogger(__name__)

BASE = "https://openapi.etsy.com/v3/application"

# Simple per-second throttle: Etsy free tier is ~5 req/s. We stay well under.
_MIN_INTERVAL = 0.25
_last_call = 0.0


def _headers() -> dict[str, str]:
    if not settings.ETSY_API_KEY:
        raise RuntimeError("ETSY_API_KEY not set (format: keystring:shared_secret)")
    return {"x-api-key": settings.ETSY_API_KEY, "Accept": "application/json"}


def _get(path: str, params: dict[str, Any] | None = None) -> dict:
    """Throttled GET against the Etsy API. Returns parsed JSON."""
    global _last_call
    wait = _MIN_INTERVAL - (time.monotonic() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.monotonic()

    url = f"{BASE}{path}"
    with httpx.Client(timeout=20.0) as client:
        r = client.get(url, headers=_headers(), params=params or {})
    if r.status_code == 429:
        # Rate limited — back off once and retry.
        log.warning("Etsy API 429 on %s — backing off 2s", path)
        time.sleep(2.0)
        with httpx.Client(timeout=20.0) as client:
            r = client.get(url, headers=_headers(), params=params or {})
    r.raise_for_status()
    return r.json()


# ---------- discovery ----------

def discover_shops(niche: str, max_listings: int = 100) -> list[EtsyShop]:
    """Search active listings by keyword; group by shop_id -> EtsyShop list."""
    log.info("Etsy API discovery for niche: %s", niche)
    data = _get("/listings/active", {"keywords": niche, "limit": min(max_listings, 100)})
    results = data.get("results") or []
    log.info("Etsy API returned %d listings for %s", len(results), niche)

    shops: dict[str, EtsyShop] = {}
    for item in results:
        shop_id = str(item.get("shop_id") or "")
        if not shop_id:
            continue
        if shop_id in shops:
            continue
        shop_name = (
            item.get("shop_name")
            or item.get("shop", {}).get("shop_name")
            or f"shop-{shop_id}"
        )
        shops[shop_id] = EtsyShop(
            shop_name=shop_name,
            shop_url=f"https://www.etsy.com/shop/{shop_name}",
            niche=niche,
            shop_id=shop_id,
        )

    log.info("Discovered %d unique shops for %s", len(shops), niche)
    return list(shops.values())


# ---------- enrichment ----------

def enrich_shop(shop: EtsyShop, max_listings: int = 200) -> EtsyShop:
    """Fetch shop profile: total_sales + listing_count. No-op if no shop_id."""
    if not shop.shop_id:
        log.warning("enrich_shop: no shop_id for %s — skipping", shop.shop_name)
        return shop
    try:
        data = _get(f"/shops/{shop.shop_id}")
        shop.shop_name = data.get("shop_name") or shop.shop_name
        shop.total_sales = data.get("transaction_sold_count") or data.get("total_sales")
        shop.listing_count = data.get("listing_active_count") or data.get("listing_count")
    except Exception as e:  # noqa: BLE001
        log.warning("Etsy API enrich failed for %s: %s", shop.shop_name, e)
    return shop


# ---------- listings ----------

def _fetch_images(listing_id: str) -> list[str]:
    try:
        data = _get(f"/listings/{listing_id}/images")
        out = []
        for img in (data.get("results") or []):
            url = img.get("url_fullxfull") or img.get("url_570xN") or img.get("url")
            if url:
                out.append(url)
        return out[:5]
    except Exception as e:  # noqa: BLE001
        log.warning("image fetch failed for %s: %s", listing_id, e)
        return []


def fetch_listings_for_shop(shop: EtsyShop, max_listings: int = 200) -> list[EtsyListing]:
    """Pull active listings for one shop with tags, description, favorites, images."""
    if not shop.shop_id:
        log.warning("fetch_listings_for_shop: no shop_id for %s — skipping", shop.shop_name)
        return []

    log.info("Etsy API fetching listings for %s", shop.shop_name)
    try:
        data = _get(
            f"/shops/{shop.shop_id}/listings",
            {"state": "active", "limit": min(max_listings, 100)},
        )
    except Exception as e:  # noqa: BLE001
        log.error("listing fetch failed for %s: %s", shop.shop_name, e)
        return []

    results = data.get("results") or []
    log.info("Got %d listings for %s", len(results), shop.shop_name)

    out: list[EtsyListing] = []
    for item in results:
        title = item.get("title") or ""
        if not title:
            continue
        listing_id = str(item.get("listing_id") or "")
        price_obj = item.get("price") or {}
        price_cents = None
        if isinstance(price_obj, dict):
            amount = price_obj.get("amount")
            divisor = price_obj.get("divisor") or 100
            if amount is not None:
                try:
                    price_cents = int(round((amount / divisor) * 100))
                except Exception:
                    price_cents = None

        images = item.get("images") or []
        image_urls = []
        for img in images:
            if isinstance(img, dict):
                u = img.get("url_fullxfull") or img.get("url_570xN") or img.get("url")
                if u:
                    image_urls.append(u)
            elif isinstance(img, str):
                image_urls.append(img)
        if not image_urls and listing_id:
            image_urls = _fetch_images(listing_id)

        out.append(EtsyListing(
            shop_name=shop.shop_name,
            listing_id=listing_id,
            listing_url=item.get("url") or f"https://www.etsy.com/listing/{listing_id}",
            title=title,
            price_cents=price_cents,
            image_urls=image_urls[:5],
            favorites=item.get("num_favorers"),
            in_carts=None,             # not exposed by API
            bought_last_24h=None,      # not exposed by API
            num_reviews=item.get("num_reviews"),
            tags=item.get("tags") or [],
            description=item.get("description") or "",
        ))

    return out
