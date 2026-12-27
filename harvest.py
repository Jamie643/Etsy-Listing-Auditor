"""Etsy harvester for a-Shell mini (iPhone).

Fetches Etsy search results for the configured niches over the phone's
residential IP, extracts listing cards, and POSTs each niche batch to
Render's /internal/ingest-candidates endpoint.

Usage:
    python harvest.py
"""

import json
import re
import time
import urllib.request
import urllib.parse
from html.parser import HTMLParser

# ---- CONFIG ----
RENDER_URL = "https://etsy-listing-auditor.onrender.com/internal/ingest-candidates"
INGEST_SECRET = "02659d610ef665c4cf3b322d08b5efda"
NICHES = ["home decor", "jewelry", "art print"]
PER_NICHE = 50
DELAY_SECONDS = 3.0


class _ListingExtractor(HTMLParser):
    """Crude HTMLParser that pulls data-listing-id anchors + nearby text."""

    def __init__(self):
        super().__init__()
        self.listings = []
        self._current = None
        self._in_title = False
        self._in_price = False
        self._text_buf = []
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        # Etsy listing cards carry data-listing-id on an <a> or wrapper
        if a.get("data-listing-id") and tag in ("a", "div", "li"):
            self._current = {
                "listing_id": a.get("data-listing-id"),
                "listing_url": a.get("href") or a.get("data-listing-url") or "",
                "title": "",
                "price_cents": None,
                "image_urls": [],
                "shop_name": "",
                "favorites": None,
                "tags": [],
                "description": "",
                "num_reviews": None,
            }
            self._depth = 0
        if self._current is not None:
            if tag == "img":
                src = a.get("src") or a.get("data-src")
                if src:
                    self._current["image_urls"].append(src)
            if a.get("class") and "currency-value" in a.get("class"):
                self._in_price = True

    def handle_endtag(self, tag):
        if self._current is not None:
            if tag in ("a", "div", "li"):
                if self._depth > 2:
                    self.listings.append(self._current)
                    self._current = None
            self._depth += 1

    def handle_data(self, data):
        if self._current is None:
            return
        t = data.strip()
        if not t:
            return
        if not self._current["title"] and len(t) > 15:
            self._current["title"] = t
        if self._in_price and re.search(r"\d", t):
            m = re.search(r"(\d[\d,]*\.?\d*)", t)
            if m:
                try:
                    self._current["price_cents"] = int(float(m.group(1).replace(",", "")) * 100)
                except Exception:
                    pass
            self._in_price = False


def fetch(url, headers):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", errors="ignore")


def harvest_niche(niche):
    q = urllib.parse.quote(niche)
    url = f"https://www.etsy.com/search?q={q}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
        ),
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
    }
    html = fetch(url, headers)
    p = _ListingExtractor()
    p.feed(html)

    # Clean / dedupe
    seen = set()
    listings = []
    for l in p.listings:
        lid = l.get("listing_id")
        if not lid or lid in seen:
            continue
        if not l.get("title") or not l.get("image_urls"):
            continue
        seen.add(lid)
        # Normalise listing_url: make absolute
        u = l.get("listing_url") or ""
        if u.startswith("/"):
            u = "https://www.etsy.com" + u
        l["listing_url"] = u or f"https://www.etsy.com/listing/{lid}"
        # Shop name is often in a nearby shop link — take from URL slug if missing
        if not l.get("shop_name"):
            m = re.search(r"/shop/([^/?#]+)", u) if u else None
            l["shop_name"] = m.group(1) if m else "unknown-shop"
        listings.append(l)
        if len(listings) >= PER_NICHE:
            break
    return listings


def post_batch(niche, listings):
    body = json.dumps({"niche": niche, "listings": listings}).encode("utf-8")
    req = urllib.request.Request(
        RENDER_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-Ingest-Secret": INGEST_SECRET,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    print("🌱 Etsy harvest starting...")
    total = 0
    for niche in NICHES:
        try:
            print(f"  → {niche} ...", end=" ", flush=True)
            listings = harvest_niche(niche)
            print(f"{len(listings)} listings found")
            if not listings:
                continue
            resp = post_batch(niche, listings)
            print(f"    POST → {resp}")
            total += len(listings)
        except Exception as e:
            print(f"    ⚠️  {niche} failed: {e}")
        time.sleep(DELAY_SECONDS)
    print(f"✅ Done. Total harvested: {total}")


if __name__ == "__main__":
    main()
EOF
