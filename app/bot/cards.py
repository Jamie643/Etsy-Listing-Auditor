"""Formats audit records into Telegram messages. Plain text — no HTML, no markdown."""


def format_card(lead: dict, audit: dict) -> str:
    """The card YOU see in Telegram — brand header + diagnosis + two fixes."""
    return (
        f"🏪 {lead['shop_name']} — {lead['listing_title']}\n"
        f"Listing: {lead['listing_url']}\n\n"
        f"🎯 DIAGNOSIS\n{audit['diagnosis']}\n\n"
        f"━━━━━━━━━━━━━━━\n"
        f"FIX 1: {audit['fix1_name']}\n"
        f"What is wrong: {audit['fix1_problem']}\n"
        f"New title: {audit['fix1_new_title']}\n"
        f"New photo: {audit['fix1_new_photo']}\n"
        f"New opening: {audit['fix1_new_opening']}\n\n"
        f"FIX 2: {audit['fix2_name']}\n"
        f"What is wrong: {audit['fix2_problem']}\n"
        f"New title: {audit['fix2_new_title']}\n"
        f"New photo: {audit['fix2_new_photo']}\n"
        f"New opening: {audit['fix2_new_opening']}\n"
    )


def format_chat_block(audit: dict) -> str:
    """The copyable Etsy chat message. Plain text — safe to paste into Etsy."""
    return (
        f"SUBJECT: {audit['chat_subject']}\n"
        f"━━━━━━━━━━━━━━━\n"
        f"{audit['chat_body']}"
    )
