"""Etsy harvester for a-Shell mini — reads harvest_input.txt created by iOS Shortcut.

File format expected (written by Shortcut Source Tool):
    ===NICHE: home decor===
    <full HTML of https://www.etsy.com/search?q=home+decor>
    ===NICHE: jewelry===
    <full HTML of https://www.etsy.com/search?q=jewelry>
    ===NICHE: art print===
    <full HTML of https://www.etsy.com/search?q=art+print>

Usage:
    python harvest.py
"""

import json
import os
import re
import urllib.request
from html.parser import HTMLParser

RENDER_URL = "https://etsy-listing-auditor.onrender.com/internal/ingest-candidates"
INGEST_SECRET = "02659d610ef665c4cf3b322d08b5efda"
INPUT_FILE = "harvest_input.txt"

MARKER = re.compile(r"===NICHE:\s*(.+?)\s*===")


class _Extractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.listings = []
        self._cur = None
        self._depth = 0
        self._price_mode = False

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
            cls = a.get("class") or ""
            if "currency-value" in cls:
                self._price_mode = True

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
        if self._price_mode:
            m = re.search(r"(\d[\d,]*\.?\d*)", t)
            if m:
                try:
                    self._cur["price_cents"] = int(float(m.group(1).replace(",", "")) * 100)
                except Exception:
                    pass
            self._price_mode = False


def parse_html(html):
    ex = _Extractor()
    ex.feed(html)
    out = []
    seen = set()
    for l in ex.listings:
        lid = l["listing_id"]
        if not lid or lid in seen:
            continue
        if not l["title"] or not l["image_urls"]:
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


def split_bundle(text):
    """Yield (niche, html) tuples from the marker-delimited bundle."""
    matches = list(MARKER.finditer(text))
    for i, m in enumerate(matches):
        niche = m.group(1)
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        yield niche, text[start:end]


def post_batch(niche, listings):
    body = json.dumps({"niche": niche, "listings": listings}).encode("utf-8")
    req = urllib.request.Request(
        RENDER_URL,
        data=body,
        headers={"Content-Type": "application/json", "X-Ingest-Secret": INGEST_SECRET},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    if not os.path.exists(INPUT_FILE):
        print(f"Missing {INPUT_FILE}. Run the Shortcut first.")
        return

    with open(INPUT_FILE, "r", encoding="utf-8", errors="ignore") as f:
        text = f.read()

    print(f"Read {len(text)} chars from {INPUT_FILE}")
    total = 0
    for niche, html in split_bundle(text):
        print(f"  -> {niche}: {len(html)} html chars", end=" ... ", flush=True)
        listings = parse_html(html)
        print(f"{len(listings)} parsed")
        if not listings:
            continue
        try:
            resp = post_batch(niche, listings)
            print(f"     POST -> {resp}")
            total += len(listings)
        except Exception as e:
            print(f"     POST failed: {e}")
    print(f"Done. Total: {total}")


if __name__ == "__main__":
    main()
