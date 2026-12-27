"""Lead-source implementations. Each module exposes the same three functions:

    discover_shops(niche: str, max_listings: int = 100) -> list[EtsyShop]
    enrich_shop(shop: EtsyShop, max_listings: int = 200) -> EtsyShop
    fetch_listings_for_shop(shop: EtsyShop, max_listings: int = 200) -> list[EtsyListing]

`app.core.lead_source` picks one at import time based on settings.LEAD_SOURCE.
"""
