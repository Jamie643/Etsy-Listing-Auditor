"""Public mini-audit page: GET /a/{slug}

Renders a standalone HTML page showing:
  - Before/after (or text-spec blueprint if no image)
  - Mobile 40-char title truncation preview
  - Benchmark callout
  - Opportunity note using favourites count
  - Etsy-first CTA + optional Gumroad link

On every non-bot GET:
  - increments audits.view_count
  - updates audits.last_viewed_at
  - fires a Telegram alert to TELEGRAM_USER_ID when:
      previous_view_count == 0  OR  last_viewed_at older than 6h
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from pathlib import Path

from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.config import settings
from app.db.client import get_db

log = logging.getLogger(__name__)

router = APIRouter()

_TEMPLATE_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))

_BOT_UA_HINTS = ("bot", "crawler", "spider", "preview", "facebookexternalhit", "slackbot")


def _looks_like_bot(request: Request) -> bool:
    ua = (request.headers.get("user-agent") or "").lower()
    return any(h in ua for h in _BOT_UA_HINTS)


async def _notify_view(slug: str, shop_name: str, shop_url: str, ig_handle: str | None, view_count: int) -> None:
    """Best-effort Telegram ping via aiogram Bot (imported lazily to avoid cycles)."""
    if not settings.TELEGRAM_BOT_TOKEN or not settings.TELEGRAM_USER_ID:
        return
    try:
        from aiogram import Bot
        bot = Bot(token=settings.TELEGRAM_BOT_TOKEN)
        ig_line = f"IG: @{ig_handle}" if ig_handle else "IG: Not stored — check Etsy About section"
        text = (
            f"👀 <b>Audit Opened!</b> (View #{view_count})\n"
            f"Shop: {shop_name}\n"
            f"Etsy: {shop_url}\n"
            f"{ig_line}\n"
            f"Page: {settings.PUBLIC_BASE_URL}/a/{slug}" if hasattr(settings, "PUBLIC_BASE_URL") else
            f"👀 <b>Audit Opened!</b> (View #{view_count})\n"
            f"Shop: {shop_name}\n"
            f"Etsy: {shop_url}\n"
            f"{ig_line}\n"
            f"Page: /a/{slug}"
        )
        await bot.send_message(chat_id=settings.TELEGRAM_USER_ID, text=text, parse_mode="HTML")
        await bot.session.close()
    except Exception as e:  # noqa: BLE001
        log.warning("view alert failed: %s", e)


@router.get("/a/{slug}", response_class=HTMLResponse)
async def audit_page(request: Request, slug: str):
    db = get_db()

    audit_res = (
        db.table("audits")
        .select("id, listing_id, diagnosis, fix1_name, fix1_new_title, fix1_new_photo, fix1_new_opening, "
                "fix2_name, fix2_new_title, fix2_new_opening, opener_body, benchmark_gap, "
                "after_image_url, mockup_mode, mockup_text_spec, view_count, last_viewed_at, slug")
        .eq("slug", slug)
        .limit(1)
        .execute()
    )
    if not audit_res.data:
        raise HTTPException(status_code=404, detail="Audit not found")

    audit = audit_res.data[0]
    listing_id = audit["listing_id"]

    listing_res = (
        db.table("listings")
        .select("title, listing_url, image_urls, favorites, price_cents, shop_id, is_benchmark")
        .eq("id", listing_id)
        .single()
        .execute()
    )
    if not listing_res.data:
        raise HTTPException(status_code=404, detail="Listing not found")
    listing = listing_res.data

    shop_res = (
        db.table("shops")
        .select("shop_name, shop_url, instagram_handle, niche")
        .eq("id", listing["shop_id"])
        .single()
        .execute()
    )
    shop = shop_res.data if shop_res.data else {}

    # View tracking (non-bot only)
    view_count = int(audit.get("view_count") or 0)
    prev_last = audit.get("last_viewed_at")
    should_notify = False

    if not _looks_like_bot(request):
        new_count = view_count + 1
        now = datetime.now(timezone.utc)
        try:
            db.table("audits").update({
                "view_count": new_count,
                "last_viewed_at": now.isoformat(),
            }).eq("id", audit["id"]).execute()
        except Exception as e:  # noqa: BLE001
            log.warning("view tracking update failed: %s", e)

        # Decide whether to ping Telegram
        if view_count == 0:
            should_notify = True
        elif prev_last:
            try:
                prev_dt = datetime.fromisoformat(prev_last.replace("Z", "+00:00"))
                if now - prev_dt > timedelta(hours=6):
                    should_notify = True
            except Exception:
                should_notify = True

        view_count = new_count

        if should_notify:
            await _notify_view(
                slug=slug,
                shop_name=shop.get("shop_name", "Unknown"),
                shop_url=shop.get("shop_url", ""),
                ig_handle=shop.get("instagram_handle"),
                view_count=view_count,
            )

    # Build template context
    first_image = (listing.get("image_urls") or [""])[0]
    title = listing.get("title") or ""
    title_40 = title[:40] + ("…" if len(title) > 40 else "")
    new_title = audit.get("fix1_new_title") or ""
    new_title_40 = new_title[:40] + ("…" if len(new_title) > 40 else "")

    mockup_mode = audit.get("mockup_mode") or "none"

    ctx = {
        "request": request,
        "audit": audit,
        "listing": listing,
        "shop": shop,
        "first_image": first_image,
        "title_original": title,
        "title_truncated": title_40,
        "new_title": new_title,
        "new_title_truncated": new_title_40,
        "mockup_mode": mockup_mode,
        "mockup_text_spec": audit.get("mockup_text_spec") or "",
        "after_image_url": audit.get("after_image_url") or "",
        "benchmark_gap": audit.get("benchmark_gap") or "",
        "diagnosis": audit.get("diagnosis") or "",
        "opener_body": audit.get("opener_body") or "",
        "favorites": listing.get("favorites") or 0,
        "view_count": view_count,
        "gumroad_url": settings.GUMROAD_URL if hasattr(settings, "GUMROAD_URL") else "",
        "your_handle": settings.YOUR_IG_HANDLE if hasattr(settings, "YOUR_IG_HANDLE") else "",
    }
    return templates.TemplateResponse("audit.html", ctx)
