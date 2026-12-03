"""Daily job: discover shops, pick underperformer listings, audit, queue.

On success: summary saved to `jobs`, cards pushed by caller.
On failure: bot sends a short alert to Telegram.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from aiogram import Bot

from app.config import settings
from app.db.client import get_db
from app.core.lead_source import discover_shops, enrich_shop, fetch_listings_for_shop, EtsyShop
from app.core.listing_picker import pick_underperformer
from app.core.gemini_audit import generate_audit, ListingInput

log = logging.getLogger(__name__)


async def _alert(bot: Bot | None, text: str) -> None:
    """Best-effort Telegram alert. Never raises."""
    if bot is None:
        return
    try:
        await bot.send_message(chat_id=settings.TELEGRAM_USER_ID, text=text)
    except Exception as e:
        log.warning("Alert send failed: %s", e)


def _shop_passes_filter(shop: EtsyShop) -> bool:
    sales = shop.total_sales or 0
    listings = shop.listing_count or 0
    if sales < settings.MIN_SHOP_SALES or sales > settings.MAX_SHOP_SALES:
        return False
    if listings < settings.MIN_LISTINGS or listings > settings.MAX_LISTINGS:
        return False
    return True


async def run_daily_job(bot: Bot | None = None) -> dict:
    """Full pipeline. Returns a summary dict for logging."""
    db = get_db()
    job_row = db.table("jobs").insert({
        "kind": "daily_push",
        "started_at": datetime.now(timezone.utc).isoformat(),
    }).execute()
    job_id = job_row.data[0]["id"] if job_row.data else None

    summary = {"shops_found": 0, "listings_found": 0, "audits_made": 0, "errors": []}

    try:
        all_shops: list[EtsyShop] = []
        for niche in settings.NICHES:
            shops = discover_shops(niche, max_listings=100)
            all_shops.extend(shops)

        summary["shops_found"] = len(all_shops)
        log.info("Discovered %d total shops across niches", len(all_shops))

        existing = db.table("shops").select("shop_name").execute()
        existing_names = {r["shop_name"] for r in existing.data} if existing.data else set()

        candidates = [s for s in all_shops if s.shop_name not in existing_names]
        log.info("%d shops are new", len(candidates))

        qualified: list[EtsyShop] = []
        for shop in candidates[:30]:
            enriched = enrich_shop(shop)
            if _shop_passes_filter(enriched):
                qualified.append(enriched)
            if len(qualified) >= settings.DAILY_CARD_TARGET * 3:
                break

        log.info("%d shops passed the filter", len(qualified))

        for shop in qualified:
            if summary["audits_made"] >= settings.DAILY_CARD_TARGET:
                break

            try:
                shop_row = db.table("shops").insert({
                    "shop_name": shop.shop_name,
                    "shop_url": shop.shop_url,
                    "niche": shop.niche,
                    "total_sales": shop.total_sales,
                    "listing_count": shop.listing_count,
                }).execute()
                shop_id = shop_row.data[0]["id"] if shop_row.data else None
                if not shop_id:
                    continue

                listings = fetch_listings_for_shop(shop)
                summary["listings_found"] += len(listings)

                if len(listings) < 3:
                    continue

                pick = pick_underperformer(listings)
                if not pick:
                    continue

                listing_row = db.table("listings").insert({
                    "shop_id": shop_id,
                    "listing_id": pick.listing_id,
                    "listing_url": pick.listing_url,
                    "title": pick.title,
                    "price_cents": pick.price_cents,
                    "image_urls": pick.image_urls,
                    "favorites": pick.favorites,
                    "in_carts": pick.in_carts,
                    "bought_last_24h": pick.bought_last_24h,
                }).execute()
                listing_uuid = listing_row.data[0]["id"] if listing_row.data else None
                if not listing_uuid:
                    continue

                audit, model_used = generate_audit(
                    ListingInput(
                        shop=shop.shop_name,
                        title=pick.title,
                        photo_urls=pick.image_urls,
                        price=f"${pick.price_cents/100:.2f}" if pick.price_cents else "",
                    ),
                    sender="James Liberty",
                )

                db.table("audits").insert({
                    "listing_id": listing_uuid,
                    "diagnosis": audit.diagnosis,
                    "fix1_name": audit.fix1.fix_name,
                    "fix1_problem": audit.fix1.what_is_wrong,
                    "fix1_new_title": audit.fix1.new_title,
                    "fix1_new_photo": audit.fix1.new_first_photo,
                    "fix1_new_opening": audit.fix1.new_opening_line,
                    "fix2_name": audit.fix2.fix_name,
                    "fix2_problem": audit.fix2.what_is_wrong,
                    "fix2_new_title": audit.fix2.new_title,
                    "fix2_new_photo": audit.fix2.new_first_photo,
                    "fix2_new_opening": audit.fix2.new_opening_line,
                    "chat_subject": audit.chat_subject,
                    "chat_body": audit.chat_body,
                    "model": model_used,
                }).execute()

                db.table("listings").update({"status": "audited"}).eq("id", listing_uuid).execute()

                summary["audits_made"] += 1
                log.info("Audit made for %s / %s", shop.shop_name, pick.title[:50])

            except Exception as e:
                log.exception("Error processing shop %s: %s", shop.shop_name, e)
                summary["errors"].append(f"{shop.shop_name}: {e}")
                continue

    except Exception as e:
        log.exception("Daily job failed")
        summary["errors"].append(str(e))
        await _alert(bot, f"⚠️ Daily run failed: {str(e)[:400]}")

    if job_id:
        db.table("jobs").update({
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "shops_found": summary["shops_found"],
            "listings_found": summary["listings_found"],
            "audits_made": summary["audits_made"],
            "error": "; ".join(summary["errors"])[:1000] if summary["errors"] else None,
        }).eq("id", job_id).execute()

    # If zero audits and there were errors, tell the operator
    if summary["audits_made"] == 0 and summary["errors"]:
        await _alert(bot, f"⚠️ Daily run finished with 0 audits. Last error: {summary['errors'][-1][:400]}")

    log.info("Daily job complete: %s", summary)
    return summary
