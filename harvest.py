"""Parse Etsy HTML passed from curl and POST to Render."""

import json
import re
import sys
import urllib.request
from html.parser import HTMLParser

RENDER_URL = "https://etsy-listing-auditor.onrender.com/internal/ingest-candidates"
INGEST_SECRET = "02659d610ef665c4cf3b322d08b5efda"

class _Extractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.listings = []
        self._cur = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("data-listing-id") and self._cur is None:
            self._cur = {
                "listing_id": a["data-listing-id"],
                "listing_url": a.get("href") or "",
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
        if self._cur is not None:
            if tag == "img":
                src = a.get("src") or a.get("data-src")
                if src:
                    self._cur["image_urls"].append(src)

    def handle_endtag(self, tag):
        if self._cur is not None and tag in ("a", "div", "li"):
            self._depth += 1
            if self._depth >= 3:
                self.listings.append(self._cur)
                self._cur = None
                self._depth = 0

    def handle_data(self, data):
        if self._cur is None:
            return
        t = data.strip()
        if not t:
            return
        if not self._cur["title"] and len(t) > 12:
            self._cur["title"] = t
        m = re.search(r"\$(\d[\d,]*\.?\d*)", t)
        if m and not self._cur["price_cents"]:
            self._cur["price_cents"] = int(float(m.group(1).replace(",", "")) * 100)

def parse_html(html):
    ex = _Extractor()
    ex.feed(html)
    out, seen = [], set()
    for l in ex.listings:
        lid = l["listing_id"]
        if not lid or lid in seen or not l["title"] or not l["image_urls"]:
            continue
        seen.add(lid)
        u = l["listing_url"]
        if u.startswith("/"):
            u = "https://www.etsy.com" + u
        l["listing_url"] = u or f"https://www.etsy.com/listing/{lid}"
        if not l["shop_name"]:
            m = re.search(r"/shop/([^/?#]+)", l["listing_url"])
            l["shop_name"] = m.group(1) if m else "unknown-shop"
        out.append(l)
    return out

def post_batch(niche, listings):
    body = json.dumps({"niche": niche, "listings": listings}).encode("utf-8")
    req = urllib.request.Request(
        RENDER_URL, data=body,
        headers={"Content-Type": "application/json", "X-Ingest-Secret": INGEST_SECRET},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))

def main():
    if len(sys.argv) < 3:
        print("Usage: python harvest.py '<niche>' <html_file>")
        return
    niche, path = sys.argv[1], sys.argv[2]
    html = open(path, "r", encoding="utf-8", errors="ignore").read()
    listings = parse_html(html)
    print(f"{niche}: {len(listings)} parsed")
    if listings:
        print("POST ->", post_batch(niche, listings))

if __name__ == "__main__":
    main()
