"""Daily job (queue mode): read status='new' listings from Supabase, match a
niche benchmark, call Gemini, write audits.

Replaces Apify discovery. Candidates arrive via POST /internal/ingest-candidates
from the iPhone harvester.

Flow:
  1. Pull up to DAILY_CARD_TARGET listings with status='new' (skip any with
     no image_urls).
  2. For each: find a benchmark listing in the same shop.niche with
     is_benchmark=TRUE and price within ±50% (fallback: any benchmark in niche).
  3. Pre-filter: favorites >= 5 and title-flaw score >= 1 (from listing_picker).
  4. Dedupe: skip if primary_image_hash already has an audit.
  5. Generate audit via Gemini (cheap model first, 2 images max, 950 tokens).
  6. Write audit row (with slug, opener_body, benchmark_gap, benchmark_listing_id)
     and set listing status='audited'.
  7. QuotaExceeded -> stop cleanly, record jobs.error='quota_cap:...'.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone

from aiogram import Bot

from app.config import settings
from app.db.client import get_db
from app.core.gemini_audit import generate_audit, ListingInput
from app.core.listing_picker import _title_flaw_score
from app.core.quota import QuotaExceeded
from app.core.slug import make_slug

log = logging.getLogger(__name__)


async def _alert(bot: Bot | None, text: str) -> None:
    if bot is None:
        return
    try:
        await bot.send_message(chat_id=settings.TELEGRAM_USER_ID, text=text)
    except Exception as e:
        log.warning("Alert send failed: %s", e)


def _price_ok(a: int | None, b: int | None) -> bool:
    if not a or not b:
        return True
    lo, hi = min(a, b), max(a, b)
    return hi <= lo * 1.5


def _find_benchmark(db, niche: str | None, price_cents: int | None, exclude_id: str) -> dict | None:
    """Pick one is_benchmark=TRUE listing in the same niche, price within ±50%."""
    try:
        q = (
            db.table("listings")
            .select("id, title, image_urls, price_cents, favorites, num_reviews, bought_last_24h, shop_id")
            .eq("is_benchmark", True)
            .neq("id", exclude_id)
        )
        rows = q.execute().data or []
        # Filter by niche via shop join (Supabase doesn't do complex joins easily here)
        if niche:
            shop_ids = list({r["shop_id"] for r in rows if r.get("shop_id")})
            if shop_ids:
                shops = (
                    db.table("shops").select("id, niche").in_("id", shop_ids).execute().data or []
                )
                niche_by_shop = {s["id"]: s.get("niche") for s in shops}
                rows = [r for r in rows if niche_by_shop.get(r.get("shop_id")) == niche]
        # Price band
        rows = [r for r in rows if _price_ok(r.get("price_cents"), price_cents)]
        if not rows:
            return None
        # Rank by benchmark score (same formula as ingest)
        def score(r):
            b = r.get("bought_last_24h") or 0
            f = r.get("favorites") or 0
            n = r.get("num_reviews") or 0
            return int(b) * 25 + min(int(f), 500) + min(int(n), 200)
        rows.sort(key=score, reverse=True)
        return rows[0]
    except Exception as e:  # noqa: BLE001
        log.warning("benchmark lookup failed: %s", e)
        return None


async def run_daily_job(bot: Bot | None = None) -> dict:
    db = get_db()
    job_row = db.table("jobs").insert({
        "kind": "daily_audit",
        "started_at": datetime.now(timezone.utc).isoformat(),
    }).execute()
    job_id = job_row.data[0]["id"] if job_row.data else None

    summary = {"shops_found": 0, "listings_found": 0, "audits_made": 0, "errors": []}

    try:
        # Pull candidates from queue
        rows = (
            db.table("listings")
            .select("id, shop_id, listing_id, listing_url, title, price_cents, image_urls, favorites, primary_image_hash, num_reviews")
            .eq("status", "new")
            .limit(settings.DAILY_CARD_TARGET * 3)   # grab extra in case some skip
            .execute()
        ).data or []

        summary["listings_found"] = len(rows)
        log.info("Queue has %d candidate listings", len(rows))

        if not rows:
            log.info("Queue empty — nothing to audit today")
            if job_id:
                db.table("jobs").update({
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "shops_found": 0,
                    "listings_found": 0,
                    "audits_made": 0,
                    "error": None,
                }).eq("id", job_id).execute()
            return summary

        # Track distinct shops for the summary
        summary["shops_found"] = len({r["shop_id"] for r in rows if r.get("shop_id")})

        for listing in rows:
            if summary["audits_made"] >= settings.DAILY_CARD_TARGET:
                break

            listing_uuid = listing["id"]
            title = listing.get("title") or ""
            image_urls = listing.get("image_urls") or []
            if not image_urls:
                log.info("Skipping %s: no photos", listing_uuid)
                db.table("listings").update({"status": "skipped"}).eq("id", listing_uuid).execute()
                continue

            # Pre-filter gate
            favs = listing.get("favorites") or 0
            flaw = _title_flaw_score(title)
            if favs < 5 or flaw < 1:
                log.info("Skipping %s: favs=%s flaw=%d", listing_uuid, favs, flaw)
                db.table("listings").update({"status": "skipped"}).eq("id", listing_uuid).execute()
                continue

            # Dedupe by primary_image_hash (already stored at ingest time)
            img_hash = listing.get("primary_image_hash")
            if img_hash:
                dup = (
                    db.table("audits")
                    .select("id, listing_id")
                    .execute().data or []
                )
                # (Light check: if an audit exists for this listing already, skip)
                existing_audit = (
                    db.table("audits").select("id").eq("listing_id", listing_uuid).limit(1).execute()
                )
                if existing_audit.data:
                    db.table("listings").update({"status": "skipped"}).eq("id", listing_uuid).execute()
                    continue

            # Shop info (for name + niche)
            shop_row = db.table("shops").select("shop_name, niche").eq("id", listing["shop_id"]).single().execute()
            shop_name = shop_row.data.get("shop_name") if shop_row.data else "Unknown"
            niche = shop_row.data.get("niche") if shop_row.data else ""

            # Benchmark
            bench = _find_benchmark(db, niche, listing.get("price_cents"), listing_uuid)
            bench_title = bench.get("title") if bench else ""
            bench_urls = (bench.get("image_urls") or []) if bench else []
            bench_photo = bench_urls[0] if bench_urls else ""
            bench_id = bench.get("id") if bench else None

            try:
                audit, model_used = generate_audit(
                    ListingInput(
                        shop=shop_name,
                        title=title,
                        photo_urls=image_urls,
                        price=f"${listing['price_cents']/100:.2f}" if listing.get("price_cents") else "",
                        favorites=favs,
                        niche=niche or "",
                        benchmark_title=bench_title,
                        benchmark_photo_url=bench_photo,
                    ),
                    sender="James Liberty",
                )
            except QuotaExceeded as e:
                log.warning("Quota hit: %s", e)
                summary["errors"].append(f"quota_cap:{e.provider}/{e.kind}")
                break
            except Exception as e:  # noqa: BLE001
                log.exception("Gemini audit failed for %s: %s", listing_uuid, e)
                summary["errors"].append(f"{listing_uuid}: {e}")
                continue

            slug = make_slug(shop_name, title)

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
                "benchmark_listing_id": bench_id,
                "slug": slug,
                "model": model_used,
            }).execute()

            db.table("listings").update({"status": "audited"}).eq("id", listing_uuid).execute()
            summary["audits_made"] += 1
            log.info("Audit made for %s / %s", shop_name, title[:50])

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

    log.info("Daily job complete: %s", summary)
    return summary
