"""Daily job (queue mode): read status='new' listings from Supabase, pre-filter,
match a niche benchmark, call Gemini, write audits.

Flow:
  1. Pull up to DAILY_CARD_TARGET*3 listings with status='new'.
  2. For each:
     a. Deterministic pre-filter via prefilter.score_listing(title, tags, description).
        Skip if flaw_score < 1 (no structural flaw = no reason to spend Gemini).
     b. Dedupe: skip if primary_image_hash already has an audit.
     c. Match a benchmark listing in the same niche, price within ±50%.
     d. Call generate_audit (quota-checked inside) with target + benchmark photo.
     e. Jaccard check opener_body against last 20 audits; retry once if too similar.
     f. Insert audit + set listing status='audited'.
  3. QuotaExceeded -> stop cleanly, record jobs.error='quota_cap:...'.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from aiogram import Bot

from app.config import settings
from app.db.client import get_db
from app.core.gemini_audit import generate_audit, ListingInput
from app.core.prefilter import score_listing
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

def _reset_quota_if_no_audits(db, summary: dict) -> None:
    """If the run made 0 audits and had errors, clear today's quota row so the
    next run isn't blocked by failed 503/429 attempts."""
    try:
        if summary.get("audits_made", 0) == 0 and summary.get("errors"):
            db.table("quota_usage").delete().eq("day", date.today().isoformat()).execute()
            log.info("Reset quota_usage for %s (0 audits, errors present)", date.today().isoformat())
    except Exception as e:  # noqa: BLE001
        log.warning("quota reset failed: %s", e)

def _price_ok(a: int | None, b: int | None) -> bool:
    if not a or not b:
        return True
    lo, hi = min(a, b), max(a, b)
    return hi <= lo * 1.5


def _benchmark_score(r: dict) -> int:
    b = r.get("bought_last_24h") or 0
    f = r.get("favorites") or 0
    n = r.get("num_reviews") or 0
    return int(b) * 25 + min(int(f), 500) + min(int(n), 200)


def _find_benchmark(db, niche: str | None, price_cents: int | None, exclude_id: str) -> dict | None:
    """Pick one is_benchmark=TRUE listing in same niche, price within ±50%."""
    try:
        rows = (
            db.table("listings")
            .select("id, title, image_urls, price_cents, favorites, num_reviews, bought_last_24h, shop_id")
            .eq("is_benchmark", True)
            .neq("id", exclude_id)
            .limit(100)
            .execute().data or []
        )
        if not rows:
            return None
        if niche:
            shop_ids = list({r["shop_id"] for r in rows if r.get("shop_id")})
            if shop_ids:
                shops = (
                    db.table("shops").select("id, niche").in_("id", shop_ids).execute().data or []
                )
                niche_by_shop = {s["id"]: s.get("niche") for s in shops}
                rows = [r for r in rows if niche_by_shop.get(r.get("shop_id")) == niche]
        rows = [r for r in rows if _price_ok(r.get("price_cents"), price_cents)]
        if not rows:
            return None
        rows.sort(key=_benchmark_score, reverse=True)
        return rows[0]
    except Exception as e:  # noqa: BLE001
        log.warning("benchmark lookup failed: %s", e)
        return None


def _jaccard(a: str, b: str) -> float:
    wa = set(re.findall(r"[a-z0-9]+", (a or "").lower()))
    wb = set(re.findall(r"[a-z0-9]+", (b or "").lower()))
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _opener_too_similar(db, opener: str) -> bool:
    """True if opener is > threshold Jaccard-similar to any of last 20 openers."""
    try:
        rows = (
            db.table("audits")
            .select("opener_body")
            .order("created_at", desc=True)
            .limit(20)
            .execute().data or []
        )
        for r in rows:
            prev = r.get("opener_body") or ""
            if prev and _jaccard(opener, prev) > settings.OPENER_JACCARD_THRESHOLD:
                return True
    except Exception as e:  # noqa: BLE001
        log.warning("jaccard check failed: %s", e)
    return False


async def run_daily_job(bot: Bot | None = None) -> dict:
    db = get_db()
    job_row = db.table("jobs").insert({
        "kind": "daily_audit",
        "started_at": datetime.now(timezone.utc).isoformat(),
    }).execute()
    job_id = job_row.data[0]["id"] if job_row.data else None

    summary = {"shops_found": 0, "listings_found": 0, "audits_made": 0, "errors": []}

    try:
        rows = (
            db.table("listings")
            .select("id, shop_id, listing_id, listing_url, title, price_cents, image_urls, favorites, primary_image_hash, num_reviews, tags, description")
            .eq("status", "new")
            .limit(settings.DAILY_CARD_TARGET * 3)
            .execute()
        ).data or []

        summary["listings_found"] = len(rows)
        log.info("Queue has %d candidate listings", len(rows))

        if not rows:
            log.info("Queue empty — nothing to audit today")
            return summary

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

            # --- Deterministic pre-filter ---
            tags = listing.get("tags") or []
            desc = listing.get("description") or ""
            flaw_score, flaw_flags = score_listing(title, tags, desc)

            # Store prefilter results on the listing for observability
            try:
                db.table("listings").update({
                    "flaw_score": flaw_score,
                    "flaw_flags": flaw_flags,
                }).eq("id", listing_uuid).execute()
            except Exception:
                pass

            if flaw_score < 1:
                log.info("Skipping %s: flaw_score=0 (clean title)", listing_uuid)
                db.table("listings").update({"status": "skipped"}).eq("id", listing_uuid).execute()
                continue

            # --- Dedupe: already has an audit? ---
            existing_audit = (
                db.table("audits").select("id").eq("listing_id", listing_uuid).limit(1).execute()
            )
            if existing_audit.data:
                db.table("listings").update({"status": "skipped"}).eq("id", listing_uuid).execute()
                continue

            # --- Shop info ---
            shop_row = db.table("shops").select("shop_name, niche").eq("id", listing["shop_id"]).single().execute()
            shop_name = shop_row.data.get("shop_name") if shop_row.data else "Unknown"
            niche = shop_row.data.get("niche") if shop_row.data else ""

            # --- Benchmark match ---
            bench = _find_benchmark(db, niche, listing.get("price_cents"), listing_uuid)
            bench_title = bench.get("title") if bench else ""
            bench_urls = (bench.get("image_urls") or []) if bench else []
            bench_photo = bench_urls[0] if bench_urls else ""
            bench_id = bench.get("id") if bench else None

            # --- Gemini ---
            try:
                audit, model_used = generate_audit(
                    ListingInput(
                        shop=shop_name,
                        title=title,
                        photo_urls=image_urls,
                        price=f"${listing['price_cents']/100:.2f}" if listing.get("price_cents") else "",
                        favorites=listing.get("favorites") or 0,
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

            # --- Jaccard opener dedupe (one retry) ---
            if _opener_too_similar(db, audit.opener_body):
                log.info("Opener too similar for %s — retrying once", listing_uuid)
                try:
                    audit, model_used = generate_audit(
                        ListingInput(
                            shop=shop_name,
                            title=title,
                            photo_urls=image_urls,
                            price=f"${listing['price_cents']/100:.2f}" if listing.get("price_cents") else "",
                            favorites=listing.get("favorites") or 0,
                            niche=niche or "",
                            benchmark_title=bench_title,
                            benchmark_photo_url=bench_photo,
                        ),
                        sender="James Liberty",
                    )
                except QuotaExceeded as e:
                    log.warning("Quota hit during retry: %s", e)
                    summary["errors"].append(f"quota_cap:{e.provider}/{e.kind}")
                    break
                except Exception as e:  # noqa: BLE001
                    log.exception("Retry failed for %s: %s", listing_uuid, e)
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
            log.info("Audit made for %s / %s (flaw=%d %s)", shop_name, title[:50], flaw_score, flaw_flags)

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

      _reset_quota_if_no_audits(db, summary)

    log.info("Daily job complete: %s", summary)
    return summary
