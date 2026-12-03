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

    # Optional at boot — only needed when the daily job actually runs.
    APIFY_API_TOKEN: str | None = os.environ.get("APIFY_API_TOKEN")

    # Model chain, verified against real availability.
    # 3.8 is best quality; 3.5-flash-lite is what actually rescued the test.
    # 2.5-flash retires Oct 20 2026 — emergency backup only.
    GEMINI_MODELS: list[str] = [
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-2.5-flash",
    ]

    # Etsy filter — approved by operator.
    MIN_SHOP_SALES: int = 50
    MAX_SHOP_SALES: int = 10_000
    MIN_LISTINGS: int = 5
    MAX_LISTINGS: int = 200

    # Niches we search (Etsy category keywords).
    NICHES: list[str] = ["home decor", "jewelry", "art print"]

    # Cards to push per day.
    DAILY_CARD_TARGET: int = 10


settings = Settings()
