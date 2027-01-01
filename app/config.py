"""Environment loading. Missing optional keys do not crash boot."""

import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    SUPABASE_URL: str = os.environ["SUPABASE_URL"]
    SUPABASE_SERVICE_KEY: str = os.environ["SUPABASE_SERVICE_KEY"]
    GEMINI_API_KEY: str = os.environ["GEMINI_API_KEY"]
    TELEGRAM_BOT_TOKEN: str = os.environ["TELEGRAM_BOT_TOKEN"]
    TELEGRAM_USER_ID: int = int(os.environ["TELEGRAM_USER_ID"])

    # Optional at boot — only needed when specific features run.
    APIFY_API_TOKEN: str | None = os.environ.get("APIFY_API_TOKEN")
    INGEST_SECRET: str | None = os.environ.get("INGEST_SECRET")
    LEAD_SOURCE: str = os.environ.get("LEAD_SOURCE", "queue")  # "queue" | "apify" | "etsy_api"

    # Model chain, cheap-first. flash-lite is default; 2.0-flash is the
    # steady fallback for 503 spikes; 2.5-flash / 3.8-flash as escalation.
    
    GEMINI_MODELS: list[str] = [
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
    ]
    # Image-gen model for the [🎨 Generate Mockup] button.
    GEMINI_IMAGE_MODEL: str = "gemini-2.5-flash-image"

    # Cost guardrails (read by gemini_audit.py, image_gen.py, quota.py).
    GEMINI_DAILY_CAP: int = 10
    MAX_DAILY_IMAGE_EDITS: int = 5
    APIFY_DAILY_RUN_CAP: int = 60
    MAX_PHOTOS_PER_AUDIT: int = 2
    MAX_OUTPUT_TOKENS: int = 2048

    # Opener dedupe threshold (Jaccard on token sets).
    OPENER_JACCARD_THRESHOLD: float = 0.55

    # Etsy filter — approved by operator.
    MIN_SHOP_SALES: int = 50
    MAX_SHOP_SALES: int = 10_000
    MIN_LISTINGS: int = 5
    MAX_LISTINGS: int = 200

    # Niches we search (Etsy category keywords).
    NICHES: list[str] = ["home decor", "jewelry", "art print"]

    # Cards to push per day.
    DAILY_CARD_TARGET: int = 10

    # Optional public info for the /a/<slug> page
    GUMROAD_URL: str | None = os.environ.get("GUMROAD_URL")
    YOUR_IG_HANDLE: str | None = os.environ.get("YOUR_IG_HANDLE")
    PUBLIC_BASE_URL: str = os.environ.get(
        "PUBLIC_BASE_URL", "https://your-render-url.onrender.com"
    )
settings = Settings()
