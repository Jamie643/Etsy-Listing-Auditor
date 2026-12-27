"""Daily job: discover shops, pick underperformer listings, audit, queue.

P0 changes vs. Phase 1:
- Schema: writes opener_body + benchmark_gap + slug (chat_body dropped).
- Quota: generate_audit now raises QuotaExceeded — caught here, job stops
  cleanly and records jobs.error='quota_cap:<provider>'.
- Gate: only call Gemini if listing flaw_score >= 1 AND favorites >= 5.
- Dedupe: skip listing if primary_image_hash already audited.
- Re-audit: shops are skipped only if last_audited_at < 7 days ago
  (was: skipped forever once inserted).
- Benchmark matching is NOT wired here yet (benchmark_photo_url="").

On success: summary saved to `jobs`, cards pushed by caller.
On failure: bot sends a short alert to Telegram.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone, timedelta

from aiogram import Bot

from app.config import settings
from app.db.client import get_db
from app.core.lead_source import discover_shops, enrich_shop, fetch_listings_for_shop, EtsyShop
from app.core.listing_picker import pick_underperformer
from app.core.gemini_audit import generate_audit, ListingInput
from app.core.quota import QuotaExceeded
from app.core.slug import make_slug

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


def _image_hash(primary_url: str) -> str:
    return hashlib.sha256(primary_url.encode("utf-8")).hexdigest()


async def run_daily_job(bot: Bot | None = None) -> dict:
    """Full pipeline. Returns a summary dict for logging."""
    db = get_db()
    job_row = db.table("jobs").insert({
        "kind": "daily_run",
        "started_at": datetime.now(timezone.utc).isoformat(),
    }).execute()
    job_id = job_row.data[0]["id"] if job_row.data else None

    summary = {"shops_found": 0, "listings_found": 0, "audits_made": 0, "errors": []}
    quota_hit = False

    try:
        all_shops: list[EtsyShop] = []
        for niche in settings.NICHES:
            shops = discover_shops(niche, max_listings=100)
            all_shops.extend(shops)

        summary["shops_found"] = len(all_shops)
        log.info("Discovered %d total shops across niches", len(all_shops))

        # Re-audit window: skip shops audited in the last 7 days.
        cutoff = datetime.now(timezone.utc) - timedelta(days=7)
        existing = db.table("shops").select("shop_name, last_audited_at").execute()
        recent_names = set()
        if existing.data:
            for r in existing.data:
                la = r.get("last_audited_at")
                if la:
                    try:
                        if datetime.fromisoformat(la.replace("Z", "+00:00")) > cutoff:
                            recent_names.add(r["shop_name"])
                    except Exception:
                        recent_names.add(r["shop_name"])
                else:
                    # inserted but never audited — allow it to be considered
                    pass

        candidates = [s for s in all_shops if s.shop_name not in recent_names]
        log.info("%d shops eligible (not audited in last 7d)", len(candidates))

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
                # Insert shop if new, else fetch existing row's id.
                existing_shop = (
                    db.table("shops").select("id")
                    .eq("shop_name", shop.shop_name).limit(1).execute()
                )
                if existing_shop.data:
                    shop_id = existing_shop.data[0]["id"]
                else:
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

                # Gate: must have enough favourites and a visible flaw.
                if (pick.favorites or 0) < 5:
                    log.info("Skipping %s: favorites=%s below 5", pick.listing_id, pick.favorites)
                    continue

                # Dedupe: skip if primary image already audited.
                primary_url = (pick.image_urls or [""])[0]
                img_hash = _image_hash(primary_url) if primary_url else None
                if img_hash:
                    dup = (
                        db.table("listings").select("id")
                        .eq("primary_image_hash", img_hash).limit(1).execute()
                    )
                    if dup.data:
                        log.info("Skipping %s: image hash already seen", pick.listing_id)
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
                    "primary_image_hash": img_hash,
                }).execute()
                listing_uuid = listing_row.data[0]["id"] if listing_row.data else None
                if not listing_uuid:
                    continue

                # Mark shop as audited now (even if Gemini later fails) so we
                # don't re-process it tomorrow.
                db.table("shops").update(
                    {"last_audited_at": datetime.now(timezone.utc).isoformat()}
                ).eq("id", shop_id).execute()

                audit, model_used = generate_audit(
                    ListingInput(
                        shop=shop.shop_name,
                        title=pick.title,
                        photo_urls=pick.image_urls,
                        price=f"${pick.price_cents/100:.2f}" if pick.price_cents else "",
                        favorites=pick.favorites or 0,
                        niche=shop.niche or "",
                        # benchmark fields intentionally empty in 1a
                        benchmark_title="",
                        benchmark_photo_url="",
                    ),
                    sender="James Liberty",
                )

                slug = make_slug(shop.shop_name, pick.title)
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
                    "opener_body": audit.opener_body,
                    "benchmark_gap": audit.benchmark_gap,
                    "slug": slug,
                    "model": model_used,
                }).execute()

                db.table("listings").update({"status": "audited"}).eq("id", listing_uuid).execute()

                summary["audits_made"] += 1
                log.info("Audit made for %s / %s", shop.shop_name, pick.title[:50])

            except QuotaExceeded as e:
                log.warning("Quota hit: %s", e)
                summary["errors"].append(f"quota_cap:{e.provider}/{e.kind}")
                quota_hit = True
                break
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

    if summary["audits_made"] == 0 and summary["errors"]:
        await _alert(bot, f"⚠️ Daily run finished with 0 audits. Last error: {summary['errors'][-1][:400]}")

    log.info("Daily job complete: %s", summary)
    return summary
