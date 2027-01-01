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
from app.core.quota import QuotaExceeded

log = logging.getLogger(__name__)
router = Router()


def _is_authorized(user_id: int) -> bool:
    return user_id == settings.TELEGRAM_USER_ID


# ---------- keyboards ----------

def _mark_sent_keyboard(listing_uuid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Mark Sent", callback_data=f"mark_sent:{listing_uuid}"),
            InlineKeyboardButton(text="⏭️ Skip", callback_data=f"skip:{listing_uuid}"),
        ],
    ])


def _post_opener_keyboard(listing_uuid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🎨 Generate Mockup", callback_data=f"mockup:{listing_uuid}"),
            InlineKeyboardButton(text="✅ Mark Sent", callback_data=f"mark_sent:{listing_uuid}"),
        ],
    ])


def _post_mockup_keyboard(listing_uuid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🔄 Regenerate", callback_data=f"mockup:{listing_uuid}"),
            InlineKeyboardButton(text="✅ Mark Sent", callback_data=f"mark_sent:{listing_uuid}"),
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
async def cb_opener_sent(callback: CallbackQuery):
    if not _is_authorized(callback.from_user.id):
        await callback.answer("Not authorized.", show_alert=True)
        return

    listing_uuid = callback.data.split(":", 1)[1]
    await callback.answer("✅ Opener logged")

    db = get_db()
    try:
        db.table("sends").insert({"listing_id": listing_uuid, "sent_kind": "opener"}).execute()
        await callback.message.edit_reply_markup(reply_markup=_post_opener_keyboard(listing_uuid))
        await callback.message.answer("Opener logged. Tap 🎨 Generate Mockup when they reply.")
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
    db = get_db()

    # Hard stop: regenerated_count < 2
    try:
        audit_row = db.table("audits").select("id, regenerated_count").eq("listing_id", listing_uuid).single().execute()
        if audit_row.data:
            rc = audit_row.data.get("regenerated_count") or 0
            if rc >= 2:
                await callback.answer("Regeneration cap reached (2).", show_alert=True)
                return
    except Exception as e:
        log.warning("audit lookup failed for %s: %s", listing_uuid, e)

    await callback.answer("🎨 Generating mockup…")

    # Pull listing title + primary photo
    try:
        listing_row = db.table("listings").select("title, image_urls").eq("id", listing_uuid).single().execute()
        title = listing_row.data.get("title") if listing_row.data else ""
        urls = (listing_row.data.get("image_urls") or []) if listing_row.data else []
        primary = urls[0] if urls else ""
    except Exception as e:
        log.exception("listing lookup failed for %s: %s", listing_uuid, e)
        await callback.message.answer(f"⚠️ Could not load listing: {e}")
        return

    if not primary:
        await callback.message.answer("⚠️ Listing has no photo to work from.")
        return

    try:
        from app.core.image_gen import generate_mockup
        result = generate_mockup(listing_uuid, title, primary)
    except QuotaExceeded as e:
        await callback.answer(f"Daily image cap reached ({e.cap}). Try tomorrow.", show_alert=True)
        return
    except Exception as e:
        log.exception("mockup failed for %s: %s", listing_uuid, e)
        await callback.message.answer(f"⚠️ Mockup failed: {e}")
        return

    # Persist result on audits
    try:
        update = {
            "mockup_mode": result.mode,
            "regenerated_count": (audit_row.data.get("regenerated_count") or 0) + 1 if audit_row.data else 1,
        }
        if result.mode == "image":
            update["after_image_url"] = result.image_url
        else:
            update["mockup_text_spec"] = result.text_spec
        db.table("audits").update(update).eq("listing_id", listing_uuid).execute()
    except Exception as e:
        log.exception("persist mockup failed: %s", e)

    # Send preview to chat
    if result.mode == "image" and result.image_url:
        try:
            await callback.message.answer_photo(photo=result.image_url, caption="🎨 Mockup generated — check for product drift. Tap 🔄 Regenerate if it looks off.")
        except Exception as e:
            log.warning("send_photo failed, sending URL text instead: %s", e)
            await callback.message.answer(f"🎨 Mockup URL: {result.image_url}")
    else:
        spec = result.text_spec or "(no text spec)"
        await callback.message.answer(f"🧭 Thumbnail Layout Blueprint (text-only fallback):\n\n{spec}")

    try:
        await callback.message.edit_reply_markup(reply_markup=_post_mockup_keyboard(listing_uuid))
    except Exception:
        pass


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
