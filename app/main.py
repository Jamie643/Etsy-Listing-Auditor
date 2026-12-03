"""Placeholder entrypoint. Replaced in Batch 5 with the real webhook mount."""

import logging

from fastapi import FastAPI

from app.config import settings

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

app = FastAPI(title="Etsy Listing Auditor")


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
    }
