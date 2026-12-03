"""FastAPI entrypoint. Webhook + internal job trigger."""

import logging

from fastapi import FastAPI, Request, HTTPException
from aiogram import Bot, Dispatcher
from aiogram.types import Update

from app.config import settings
from app.bot.handlers import router as bot_router
from app.core.daily_job import run_daily_job
from app.core.push import push_daily_cards

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

app = FastAPI(title="Etsy Listing Auditor")

bot = Bot(token=settings.TELEGRAM_BOT_TOKEN)
dp = Dispatcher()
dp.include_router(bot_router)


@app.get("/")
def root():
    return {"status": "ok", "service": "etsy-listing-auditor"}


@app.get("/health")
def health():
    return {"ok": True}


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
    """POST version — used by GitHub Actions cron."""
    try:
        summary = run_daily_job()
        pushed = await push_daily_cards(bot)
        summary["pushed"] = pushed
        return {"ok": True, "summary": summary}
    except Exception as e:
        log.exception("Manual daily job failed")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/internal/run-daily-test")
async def trigger_daily_job_test():
    """GET version — click this in your browser to test the pipeline."""
    return await trigger_daily_job()


@app.post("/webhook")
async def telegram_webhook(request: Request):
    """Telegram sends updates here."""
    try:
        update_data = await request.json()
        update = Update.model_validate(update_data, context={"bot": bot})
        await dp.feed_update(bot, update)
        return {"ok": True}
    except Exception as e:
        log.exception("webhook failed")
        raise HTTPException(status_code=500, detail=str(e))
