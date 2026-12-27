"""Apify Etsy scrapers — discovery + enrichment.

Discovery: epicscrapers/etsy-scraper (keyword search, returns shop names + listings)
Enrichment: epicscrapers/etsy-shop-scraper (known shop URLs, returns cart counts + favorites)

Selected when settings.LEAD_SOURCE == "apify".
"""

from __future__ import annotations

import logging
from pydantic import BaseModel

from apify_client import ApifyClient

from app.config import settings

log = logging.getLogger(__name__)

DISCOVERY_ACTOR = "epicscrapers/etsy-scraper"
ENRICH_ACTOR = "epicscrapers/etsy-shop-scraper"


class EtsyShop(BaseModel):
    shop_name: str
    shop_url: str
    total_sales: int | None = None
    listing_count: int | None = None
    niche: str | None = None
    shop_id: str | None = None        # populated by Etsy API source; nullable for Apify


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
    num_reviews: int | None = None    # added for benchmark scoring
    tags: list[str] = []
    description: str = ""
