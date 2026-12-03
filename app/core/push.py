"""Push ready audits to Telegram as cards."""

import logging

from aiogram import Bot

from app.config import settings
from app.db.client import get_db
from app.bot.cards import format_card, format_chat_block
from app.bot.handlers import _mark_sent_keyboard

log = logging.getLogger(__name__)


async def push_daily_cards(bot: Bot) -> int:
    """Send cards for every audited-but-not-yet-pushed listing.

    Returns the number of cards sent.
    """
    db = get_db()

    # Listings with status 'audited' that have an audit row — these are ready to push
    result = (
        db.table("listings")
        .select("id, shop_id, title, listing_url, status")
        .eq("status", "audited")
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

            # Pull shop
            shop_row = db.table("shops").select("shop_name").eq("id", listing["shop_id"]).single().execute()
            shop_name = shop_row.data.get("shop_name") if shop_row.data else "Unknown"

            # Pull audit
            audit_row = db.table("audits").select("*").eq("listing_id", listing_uuid).single().execute()
            if not audit_row.data:
                log.warning("No audit for listing %s, skipping push", listing_uuid)
                continue
            audit = audit_row.data

            # Two messages: card, then chat block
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
                reply_markup=_mark_sent_keyboard(listing_uuid),
            )

            chat_text = format_chat_block(audit)
            await bot.send_message(
                chat_id=settings.TELEGRAM_USER_ID,
                text=chat_text,
            )

            sent += 1
            log.info("Pushed audit card for %s (%s)", shop_name, listing_uuid)

        except Exception as e:
            log.exception("Failed to push listing %s: %s", listing.get("id"), e)
            continue

    log.info("Pushed %d cards", sent)
    return sent
