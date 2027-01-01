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


def _safe_image_url(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return value.strip()


def _slug_for(shop_name: str, title: str, listing_uuid: str) -> str:
    shop_part = re.sub(r"[^a-z0-9]+", "-", shop_name.lower()).strip("-")
    words = re.findall(r"[a-z0-9]+", title.lower())[:4]
    title_part = "-".join(words) or "listing"
    short_hash = hashlib.sha256(listing_uuid.encode("utf-8")).hexdigest()[:8]
    return f"shop-{shop_part}-{title_part}-{short_hash}"


def _photo(url: str, alt: str) -> str:
    if url:
        return f'<img src="{html.escape(url, quote=True)}" alt="{html.escape(alt, quote=True)}">'
    return (
        '<div class="photo-placeholder">'
        '<span>Original listing photo unavailable</span></div>'
    )


def _render_audit_html(
    listing: dict,
    shop: dict,
    audit: dict,
    page: dict | None = None,
) -> str:
    title = str(listing.get("title") or "Untitled listing")
    image_urls = listing.get("image_urls")
    before_url = _safe_image_url(image_urls[0]) if isinstance(image_urls, list) and image_urls else ""

    after_url = _safe_image_url(audit.get("after_image_url"))
    if not after_url and page:
        after_url = _safe_image_url(page.get("after_image_url"))

    blueprint = (
        (page or {}).get("thumbnail_layout_blueprint")
        or audit.get("thumbnail_layout_blueprint")
        or audit.get("mockup_text_spec")
        or audit.get("fix1_new_photo")
        or audit.get("fix2_new_photo")
        or "Reshoot the product in soft natural light against a clean background."
    )
    after_title = audit.get("fix1_new_title") or title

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

    diagnosis = audit.get("diagnosis")
    what_they_did_right = (
        audit.get("what_they_did_right")
        or audit.get("what_they_did_well")
        or audit.get("strengths")
    )
    shop_name = shop.get("shop_name") or "Etsy shop"

    after_section = (
        f'<img src="{html.escape(after_url, quote=True)}" '
        f'alt="{html.escape(str(after_title), quote=True)}">'
        f"<p>{html.escape(str(after_title))}</p>"
        if after_url
        else (
            '<div class="blueprint">'
            "<h3>Picture idea (layout blueprint)</h3>"
            f"<p>{html.escape(str(blueprint))}</p>"
            "</div>"
        )
    )

    return f"""<!doctype html>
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
    img {{ width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 10px; }}
    .photo-placeholder, .blueprint {{ min-height: 180px; padding: 20px; box-sizing: border-box; border-radius: 10px; background: #eee9e2; }}
    .photo-placeholder {{ display: grid; place-items: center; text-align: center; }}
    .blueprint {{ display: flex; flex-direction: column; justify-content: center; }}
    .blueprint h3 {{ margin-top: 0; }}
    .cta {{ background: #193b2e; color: white; text-align: center; font-size: 1.15rem; font-weight: 700; }}
  </style>
</head>
<body>
  <main>
    <header>
      <p>{html.escape(str(shop_name))}</p>
      <h1>Listing before &amp; after</h1>
      {f'<section class="card"><h2>Diagnosis</h2><p>{html.escape(str(diagnosis))}</p></section>' if diagnosis else ""}
      {f'<section class="card"><h2>What they did right</h2><p>{html.escape(str(what_they_did_right))}</p></section>' if what_they_did_right else ""}
    </header>
    <div class="comparison">
      <section class="card">
        <h2>Before</h2>
        {_photo(before_url, title)}
        <p>{html.escape(title)}</p>
      </section>
      <section class="card">
        <h2>After</h2>
        {after_section}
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


def build_audit_page(listing_uuid: str, page_slug: str | None = None) -> str:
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
        .select("id, shop_name")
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

    existing_page = (
        db.table("audit_pages")
        .select("*")
        .eq("listing_id", listing_uuid)
        .limit(1)
        .execute()
    )
    page = existing_page.data[0] if existing_page.data else {}
    title = listing.get("title") or "Untitled listing"
    shop_name = str(shop.get("shop_name") or "").strip() or str(shop["id"])
    slug = page_slug or page.get("slug") or _slug_for(shop_name, title, listing_uuid)
    page_html = _render_audit_html(listing, shop, audit, page)
    db.table("audit_pages").upsert(
        {
            "slug": slug,
            "listing_id": listing_uuid,
            "html": page_html,
            "created_at": page.get("created_at") or datetime.now(timezone.utc).isoformat(),
            "after_image_url": page.get("after_image_url") or audit.get("after_image_url"),
            "thumbnail_layout_blueprint": (
                page.get("thumbnail_layout_blueprint")
                or audit.get("thumbnail_layout_blueprint")
                or audit.get("mockup_text_spec")
            ),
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
