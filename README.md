# Etsy Listing Auditor

Telegram-driven audit machine for active Etsy shops. Finds mid-performing
listings, diagnoses why they are losing the click, and delivers two concrete
fixes to the operator's Telegram for manual outreach via Etsy chat.

## Phase 1
- Weekly Apify pull: discover active Etsy shops in three saturated niches
- Filter: 50-10,000 lifetime sales, 5-200 active listings
- Per shop: rank listings by favourites/cart-adds, skip the top performer,
  pick a mid-performer with a visible flaw
- Gemini: diagnose the listing photo + title, rewrite both
- Telegram: push 10 audit cards/day, manual copy into Etsy chat, [Mark Sent]

## Stack
- FastAPI + aiogram
- Supabase (Postgres)
- Google Gemini
- Apify (Etsy shop + listing scraper)
- Render + GitHub Actions

## Status
Phase 1 — in build.
