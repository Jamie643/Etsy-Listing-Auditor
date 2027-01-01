"""FastAPI entrypoint. Webhook + internal job trigger."""

import asyncio
import logging

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse
from aiogram import Bot, Dispatcher
from aiogram.types import Update

from app.config import settings
from app.bot.handlers import router as bot_router
from app.db.client import get_db
from app.core.daily_job import run_daily_job
from app.core.push import push_daily_cards
from app.core.ingest import ingest_batch
from app.core.audit_page import build_audit_page
from app.web.audit_page import audit_page as serve_legacy_audit_page
from app.web.audit_page import router as audit_page_router

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

app = FastAPI(title="Etsy Listing Auditor")

bot = Bot(token=settings.TELEGRAM_BOT_TOKEN)
dp = Dispatcher()
dp.include_router(bot_router)


@app.get("/a/{slug}", response_class=HTMLResponse)
async def serve_audit_page(request: Request, slug: str):
    try:
        result = await asyncio.to_thread(
            lambda: (
                get_db()
                .table("audit_pages")
                .select("*")
                .eq("slug", slug)
                .limit(1)
                .execute()
            )
        )
    except Exception as e:
        log.exception("Audit page lookup failed for %s", slug)
        raise HTTPException(
            status_code=503,
            detail="Audit page is temporarily unavailable",
        ) from e

    if not result.data:
        try:
            return await serve_legacy_audit_page(request, slug)
        except HTTPException as e:
            if e.status_code == 404:
                raise
            log.exception("Legacy audit page lookup failed for %s", slug)
            raise HTTPException(
                status_code=503,
                detail="Audit page is temporarily unavailable",
            ) from e
        except Exception as e:
            log.exception("Legacy audit page rendering failed for %s", slug)
            raise HTTPException(
                status_code=503,
                detail="Audit page is temporarily unavailable",
            ) from e

    page = result.data[0]
    saved_html = page.get("html")
    listing_uuid = page.get("listing_id")
    if listing_uuid:
        try:
            await asyncio.to_thread(build_audit_page, str(listing_uuid), slug)
            refreshed = await asyncio.to_thread(
                lambda: (
                    get_db()
                    .table("audit_pages")
                    .select("html")
                    .eq("slug", slug)
                    .limit(1)
                    .execute()
                )
            )
            if refreshed.data and isinstance(refreshed.data[0].get("html"), str):
                return HTMLResponse(content=refreshed.data[0]["html"])
        except Exception:
            log.exception("Audit page refresh failed for %s", slug)

    if isinstance(saved_html, str) and saved_html.strip():
        return HTMLResponse(content=saved_html)
    raise HTTPException(status_code=503, detail="Audit page content is unavailable")


@app.get("/")
def root():
    return {"status": "ok", "service": "etsy-listing-auditor"}


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/internal/build-page/{listing_uuid}")
async def trigger_build_page(listing_uuid: str):
    from app.core.audit_page import build_audit_page

    url = await asyncio.to_thread(build_audit_page, listing_uuid)
    return {"ok": True, "url": url}


@app.get("/whoami")
def whoami():
    return {
        "telegram_user_id": settings.TELEGRAM_USER_ID,
        "gemini_models": settings.GEMINI_MODELS,
        "has_supabase_url": bool(settings.SUPABASE_URL),
        "has_supabase_key": bool(settings.SUPABASE_SERVICE_KEY),
        "has_gemini_key": bool(settings.GEMINI_API_KEY),
        "has_telegram_token": bool(settings.TELEGRAM_BOT_TOKEN),
        "has_apify_token": bool(settings.APIFY_API_TOKEN),
        "niches": settings.NICHES,
        "daily_target": settings.DAILY_CARD_TARGET,
    }


@app.post("/internal/run-daily")
async def trigger_daily_job():
    try:
        summary = await run_daily_job(bot=bot)
        pushed = await push_daily_cards(bot)
        summary["pushed"] = pushed
        return {"ok": True, "summary": summary}
    except Exception as e:
        log.exception("Manual daily job failed")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/internal/run-daily-test")
async def trigger_daily_job_test():
    return await trigger_daily_job()


@app.post("/internal/ingest-candidates")
async def ingest_candidates(request: Request):
    """Receive candidate listings from the iPhone harvester.

    Auth: header X-Ingest-Secret must match settings.INGEST_SECRET.
    """
    if not settings.INGEST_SECRET:
        raise HTTPException(status_code=503, detail="INGEST_SECRET not configured on server")
    if request.headers.get("X-Ingest-Secret") != settings.INGEST_SECRET:
        raise HTTPException(status_code=401, detail="Invalid ingest secret")

    try:
        payload = await request.json()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {e}")

    if not isinstance(payload, dict) or "listings" not in payload:
        raise HTTPException(status_code=400, detail="Payload must be {niche, listings:[...]}")

    try:
        counts = ingest_batch(payload)
        return {"ok": True, "counts": counts}
    except Exception as e:
        log.exception("ingest failed")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/webhook")
async def telegram_webhook(request: Request):
    try:
        update_data = await request.json()
        update = Update.model_validate(update_data, context={"bot": bot})
        await dp.feed_update(bot, update)
        return {"ok": True}
    except Exception as e:
        log.exception("webhook failed")
        raise HTTPException(status_code=500, detail=str(e))


app.include_router(audit_page_router)
