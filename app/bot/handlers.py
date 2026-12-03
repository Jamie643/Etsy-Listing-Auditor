"""Telegram bot handlers — Phase 1 single-user.

Only [Mark Sent] button is exposed. Copy Email and Regenerate are hidden
until we need them — their logic will be added in a later batch.
"""

import logging

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import CommandStart, Command

from app.config import settings
from app.db.client import get_db

log = logging.getLogger(__name__)
router = Router()


def _is_authorized(user_id: int) -> bool:
    return user_id == settings.TELEGRAM_USER_ID


def _mark_sent_keyboard(listing_uuid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Mark Sent", callback_data=f"sent:{listing_uuid}")],
    ])


@router.message(CommandStart())
async def cmd_start(message: Message):
    if not _is_authorized(message.from_user.id):
        await message.answer("⛔ Not authorized.")
        return
    await message.answer(
        "👋 <b>Etsy Listing Auditor</b> is online.\n\n"
        "Audit cards will arrive here each morning. Tap ✅ Mark Sent after "
        "you've sent the chat message on Etsy.\n\n"
        "Commands: /status",
        parse_mode="HTML",
    )


@router.message(Command("status"))
async def cmd_status(message: Message):
    if not _is_authorized(message.from_user.id):
        await message.answer("⛔ Not authorized.")
        return
    db = get_db()
    try:
        listings = db.table("listings").select("id", count="exact").eq("status", "audited").execute()
        audits = db.table("audits").select("id", count="exact").execute()
        sends = db.table("sends").select("id", count="exact").execute()
        await message.answer(
            f"📊 <b>Status</b>\n"
            f"• Audits waiting to send: {listings.count or 0}\n"
            f"• Total audits made: {audits.count or 0}\n"
            f"• Emails/chats marked sent: {sends.count or 0} / 50 goal",
            parse_mode="HTML",
        )
    except Exception as e:
        log.exception("status failed")
        await message.answer(f"⚠️ Status error: {e}")


@router.callback_query(F.data.startswith("sent:"))
async def cb_mark_sent(callback: CallbackQuery):
    if not _is_authorized(callback.from_user.id):
        await callback.answer("Not authorized.", show_alert=True)
        return

    listing_uuid = callback.data.split(":", 1)[1]

    # Instant acknowledgement so the button never feels stuck
    await callback.answer("✅ Marked sent")

    db = get_db()
    try:
        # Single insert, single update. Fast.
        db.table("sends").insert({"listing_id": listing_uuid}).execute()
        db.table("listings").update({"status": "sent"}).eq("id", listing_uuid).execute()

        # Remove the button so it can't be double-tapped
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass  # message may be too old to edit; that's fine

        await callback.message.answer("✅ Logged as sent.")
    except Exception as e:
        log.exception("mark sent failed")
        await callback.message.answer(f"⚠️ Could not log sent: {e}")
