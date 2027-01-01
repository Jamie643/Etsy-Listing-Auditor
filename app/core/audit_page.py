"""Build and persist a static before-and-after audit page."""

import hashlib
import html
import logging
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from app.config import settings
from app.db.client import get_db

log = logging.getLogger(__name__)


def _safe_image_url(value: str | None) -> str:
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return value


def _slug_for(title: str, listing_uuid: str) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower())[:4]
    title_part = "-".join(words) or "listing"
    short_hash = hashlib.sha256(listing_uuid.encode("utf-8")).hexdigest()[:8]
    return f"{title_part}-{short_hash}"


def _photo(url: str, alt: str, fallback: str) -> str:
    if url:
        return f'<img src="{html.escape(url, quote=True)}" alt="{html.escape(alt, quote=True)}">'
    return f'<div class="photo-placeholder">{html.escape(fallback)}</div>'


def build_audit_page(listing_uuid: str) -> str:
    db = get_db()

    listing_result = (
        db.table("listings")
        .select("id, shop_id, title, image_urls")
        .eq("id", listing_uuid)
        .limit(1)
        .execute()
    )
    if not listing_result.data:
        raise ValueError(f"Listing {listing_uuid} was not found")
    listing = listing_result.data[0]

    shop_result = (
        db.table("shops")
        .select("shop_name")
        .eq("id", listing["shop_id"])
        .limit(1)
        .execute()
    )
    if not shop_result.data:
        raise ValueError(f"Shop for listing {listing_uuid} was not found")
    shop = shop_result.data[0]

    audit_result = (
        db.table("audits")
        .select("*")
        .eq("listing_id", listing_uuid)
        .limit(1)
        .execute()
    )
    if not audit_result.data:
        raise ValueError(f"Audit for listing {listing_uuid} was not found")
    audit = audit_result.data[0]

    title = listing.get("title") or "Untitled listing"
    fixes = []
    for number in (1, 2):
        fix_name = audit.get(f"fix{number}_name") or f"Fix {number}"
        details = [
            audit.get(f"fix{number}_problem"),
            audit.get(f"fix{number}_new_title"),
            audit.get(f"fix{number}_new_photo"),
            audit.get(f"fix{number}_new_opening"),
        ]
        detail_html = "".join(
            f"<li>{html.escape(str(detail))}</li>"
            for detail in details
            if detail
        )
        fixes.append(
            f"<section><h3>{html.escape(str(fix_name))}</h3>"
            f"<ul>{detail_html}</ul></section>"
        )

    image_urls = listing.get("image_urls") or []
    before_url = _safe_image_url(image_urls[0]) if image_urls else ""
    after_url = _safe_image_url(audit.get("after_image_url"))
    if not after_url:
        after_url = _safe_image_url(audit.get("fix1_new_photo"))
    after_fallback = audit.get("fix1_new_photo") or "Suggested photo improvements"
    after_title = audit.get("fix1_new_title") or title
    shop_name = shop.get("shop_name") or "Etsy shop"

    page_html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Listing audit — {html.escape(title)}</title>
  <style>
    body {{ margin: 0; background: #f5f3ef; color: #24211f; font: 16px/1.5 system-ui, sans-serif; }}
    main {{ max-width: 760px; margin: 0 auto; padding: 32px 20px; }}
    .card {{ background: white; border-radius: 14px; padding: 22px; margin: 18px 0; }}
    .comparison {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 16px; }}
    img, .photo-placeholder {{ width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 10px; }}
    .photo-placeholder {{ display: grid; place-items: center; padding: 12px; box-sizing: border-box; background: #eee9e2; text-align: center; }}
    .cta {{ background: #193b2e; color: white; text-align: center; font-size: 1.15rem; font-weight: 700; }}
  </style>
</head>
<body>
  <main>
    <header><p>{html.escape(shop_name)}</p><h1>Listing before &amp; after</h1></header>
    <div class="comparison">
      <section class="card">
        <h2>Before</h2>
        {_photo(before_url, title, "Original listing photo unavailable")}
        <p>{html.escape(title)}</p>
      </section>
      <section class="card">
        <h2>After</h2>
        {_photo(after_url, after_title, str(after_fallback))}
        <p>{html.escape(str(after_title))}</p>
      </section>
    </div>
    <div class="card">
      <h2>Two fixes to improve this listing</h2>
      {''.join(fixes)}
    </div>
    <div class="card cta">Want me to do this for your top 5 listings? $49</div>
  </main>
</body>
</html>"""

    slug = _slug_for(title, listing_uuid)
    db.table("audit_pages").upsert(
        {
            "slug": slug,
            "listing_id": listing_uuid,
            "html": page_html,
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
        on_conflict="slug",
    ).execute()

    base_url = settings.PUBLIC_BASE_URL.rstrip("/")
    if not os.environ.get("PUBLIC_BASE_URL"):
        log.warning(
            "PUBLIC_BASE_URL is not configured; generated placeholder link for %s",
            listing_uuid,
        )
    return f"{base_url}/a/{slug}"
