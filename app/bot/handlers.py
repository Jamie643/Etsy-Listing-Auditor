"""Telegram bot handlers — Phase 1 single-user, 3-callback card state machine.

Card states:
  new              -> [✅ Mark Sent] [⏭️ Skip]
  sent             -> [🌱 Genuine Reply — Build Page]
"""

import asyncio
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


# ---------- keyboards ----------

def _mark_sent_keyboard(listing_uuid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Opener Sent", callback_data=f"opener_sent:{listing_uuid}"),
            InlineKeyboardButton(text="⏭️ Skip", callback_data=f"skip:{listing_uuid}"),
        ],
    ])


def _post_opener_keyboard(listing_uuid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="🖼️ Generate Mockup",
                callback_data=f"mockup:{listing_uuid}",
            ),
        ],
    ])


def _genuine_reply_keyboard(listing_uuid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="🌱 Genuine Reply — Build Page",
                callback_data=f"genuine:{listing_uuid}",
            ),
        ],
    ])


# ---------- commands ----------

@router.message(CommandStart())
async def cmd_start(message: Message):
    if not _is_authorized(message.from_user.id):
        await message.answer("⛔ Not authorized.")
        return
    await message.answer(
        "👋 <b>Etsy Listing Auditor</b> is online.\n\n"
        "Audit cards arrive here each morning. Tap ✅ Opener Sent after you "
        "send the zero-link opener on Etsy. Then 🎨 Generate Mockup when they "
        "reply, and 🔗 Link Sent when you paste the /a/slug link.\n\n"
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
        audited = db.table("listings").select("id", count="exact").eq("status", "audited").execute()
        pushed = db.table("listings").select("id", count="exact").eq("status", "audited").not_.is_("pushed_at", "null").execute()
        audits = db.table("audits").select("id", count="exact").execute()
        sends = db.table("sends").select("id", count="exact").execute()
        await message.answer(
            f"📊 <b>Status</b>\n"
            f"• Audited, waiting to push: {audited.count or 0}\n"
            f"• Pushed, waiting for you: {pushed.count or 0}\n"
            f"• Total audits made: {audits.count or 0}\n"
            f"• Sends logged: {sends.count or 0} / 50 goal",
            parse_mode="HTML",
        )
    except Exception as e:
        log.exception("status failed")
        await message.answer(f"⚠️ Status error: {e}")


# ---------- callbacks ----------

@router.callback_query(F.data.startswith("opener_sent:"))
@router.callback_query(F.data.startswith("sent:"))
@router.callback_query(F.data.startswith("opener:"))
async def cb_opener_sent(callback: CallbackQuery):
    if not _is_authorized(callback.from_user.id):
        await callback.answer("Not authorized.", show_alert=True)
        return

    listing_uuid = callback.data.split(":", 1)[1]
    await callback.answer("✅ Opener logged")

    db = get_db()
    try:
        await asyncio.to_thread(
            lambda: db.table("sends")
            .insert({"listing_id": listing_uuid, "sent_kind": "opener"})
            .execute()
        )
        await callback.message.edit_reply_markup(reply_markup=_post_opener_keyboard(listing_uuid))
    except Exception as e:
        log.exception("opener_sent failed")
        await callback.message.answer(f"⚠️ Could not log opener: {e}")


@router.callback_query(F.data.startswith("skip:"))
async def cb_skip(callback: CallbackQuery):
    if not _is_authorized(callback.from_user.id):
        await callback.answer("Not authorized.", show_alert=True)
        return

    listing_uuid = callback.data.split(":", 1)[1]
    await callback.answer("⏭️ Skipped")

    db = get_db()
    try:
        db.table("listings").update({"status": "skipped"}).eq("id", listing_uuid).execute()
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
    except Exception as e:
        log.exception("skip failed")
        await callback.message.answer(f"⚠️ Could not skip: {e}")


@router.callback_query(F.data.startswith("mockup:"))
async def cb_mockup(callback: CallbackQuery):
    if not _is_authorized(callback.from_user.id):
        await callback.answer("Not authorized.", show_alert=True)
        return

    listing_uuid = callback.data.split(":", 1)[1]
    await callback.answer("Generating...")
    try:
        from app.core.audit_page import build_audit_page

        url = await asyncio.to_thread(build_audit_page, listing_uuid)
        await callback.bot.send_message(
            chat_id=settings.TELEGRAM_USER_ID,
            text=url,
        )
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception as e:
        log.exception("audit page generation failed for %s", listing_uuid)
        await callback.message.answer(f"⚠️ Could not build the audit page: {e}")


@router.callback_query(F.data.startswith("mark_sent:"))
@router.callback_query(F.data.startswith("link_sent:"))
async def cb_mark_sent(callback: CallbackQuery):
    if not _is_authorized(callback.from_user.id):
        await callback.answer("Not authorized.", show_alert=True)
        return

    listing_uuid = callback.data.split(":", 1)[1]
    await callback.answer("✅ Marked sent")

    db = get_db()
    try:
        await asyncio.to_thread(
            lambda: db.table("sends").upsert(
                {"listing_id": listing_uuid, "reply_type": "sent"},
                on_conflict="listing_id",
            ).execute()
        )
        await asyncio.to_thread(
            lambda: db.table("listings")
            .update({"status": "sent"})
            .eq("id", listing_uuid)
            .execute()
        )
        await callback.message.edit_reply_markup(
            reply_markup=_genuine_reply_keyboard(listing_uuid)
        )
        await callback.message.answer("✅ Marked as sent.")
    except Exception as e:
        log.exception("mark_sent failed")
        await callback.message.answer(f"⚠️ Could not mark as sent: {e}")


@router.callback_query(F.data.startswith("genuine:"))
async def cb_genuine(callback: CallbackQuery):
    if not _is_authorized(callback.from_user.id):
        await callback.answer("Not authorized.", show_alert=True)
        return

    listing_uuid = callback.data.split(":", 1)[1]
    await callback.answer("Building page...")

    db = get_db()
    try:
        await asyncio.to_thread(
            lambda: db.table("sends")
            .update({"reply_type": "genuine"})
            .eq("listing_id", listing_uuid)
            .execute()
        )
        from app.core.audit_page import build_audit_page

        page_url = await asyncio.to_thread(build_audit_page, listing_uuid)
        await callback.bot.send_message(
            chat_id=settings.TELEGRAM_USER_ID,
            text=page_url,
        )
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception as e:
        log.exception("genuine reply logging failed")
        await callback.message.answer(f"⚠️ Could not build the audit page: {e}")
