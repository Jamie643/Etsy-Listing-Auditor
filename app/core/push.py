"""Push ready audits to Telegram as cards.

Changes vs. Phase 1:
- Only push listings with status='audited' AND pushed_at IS NULL.
- Cap at settings.DAILY_CARD_TARGET per run (was unlimited).
- Set pushed_at=NOW() after a successful send so a re-run doesn't re-push.
- Card now carries the [✅ Opener Sent] [⏭️ Skip] buttons (from handlers).
"""

import logging
from datetime import datetime, timezone

from aiogram import Bot

from app.config import settings
from app.db.client import get_db
from app.bot.cards import format_card
from app.bot.handlers import _opener_keyboard

log = logging.getLogger(__name__)


async def push_daily_cards(bot: Bot) -> int:
    """Send cards for audited, not-yet-pushed listings.

    Returns the number of cards sent.
    """
    db = get_db()

    result = (
        db.table("listings")
        .select("id, shop_id, title, listing_url, status, pushed_at")
        .eq("status", "audited")
        .is_("pushed_at", "null")
        .limit(settings.DAILY_CARD_TARGET)
        .execute()
    )
    listings = result.data or []
    if not listings:
        log.info("No audited listings waiting to push")
        return 0

    sent = 0
    for listing in listings:
        try:
            listing_uuid = listing["id"]

            shop_row = db.table("shops").select("shop_name").eq("id", listing["shop_id"]).single().execute()
            shop_name = shop_row.data.get("shop_name") if shop_row.data else "Unknown"

            audit_row = db.table("audits").select("*").eq("listing_id", listing_uuid).single().execute()
            if not audit_row.data:
                log.warning("No audit for listing %s, skipping push", listing_uuid)
                continue
            audit = audit_row.data

            card_text = format_card(
                {
                    "shop_name": shop_name,
                    "listing_title": listing["title"],
                    "listing_url": listing["listing_url"],
                },
                audit,
            )
            await bot.send_message(
                chat_id=settings.TELEGRAM_USER_ID,
                text=card_text,
                reply_markup=_opener_keyboard(listing_uuid),
            )

            # Mark pushed so a re-run doesn't re-send the same card.
            db.table("listings").update(
                {"pushed_at": datetime.now(timezone.utc).isoformat()}
            ).eq("id", listing_uuid).execute()

            sent += 1
            log.info("Pushed audit card for %s (%s)", shop_name, listing_uuid)

        except Exception as e:
            log.exception("Failed to push listing %s: %s", listing.get("id"), e)
            continue

    log.info("Pushed %d cards", sent)
    return sent
