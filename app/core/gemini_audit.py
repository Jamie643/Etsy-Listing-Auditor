"""Gemini listing-audit generator — Phase 1 locked prompt, P0/P2.5 upgrades.

- Model order is cheap-first with fallbacks (flash-lite -> 2.0-flash -> 2.5-flash -> 3.8-flash).
- Quota: we CHECK the cap before calling, but only INCREMENT on success, so 503/429
  failures never burn the daily budget.
- Up to MAX_PHOTOS_PER_AUDIT images (target + benchmark = 2).
- max_output_tokens capped (settings.MAX_OUTPUT_TOKENS).
- ListingAudit: diagnosis, fix1, fix2, opener_body, benchmark_gap.
- ListingInput: target + optional benchmark + favorites/niche.
- Compatible with google-genai 1.0.0 (no HttpRetryOptions).
"""

from __future__ import annotations

import json
import logging
from datetime import date

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.config import settings
from app.db.client import get_db
from app.core.quota import QuotaExceeded

log = logging.getLogger(__name__)


# ---------- I/O models ----------

class ListingInput(BaseModel):
    shop: str
    title: str
    photo_urls: list[str]
    price: str = ""
    favorites: int | None = None
    in_carts: int | None = None
    bought_last_24h: int | None = None
    benchmarks: list[dict] = Field(default_factory=list)
    niche: str = ""
    benchmark_title: str = ""
    benchmark_photo_url: str = ""


class ListingFix(BaseModel):
    fix_name: str
    what_is_wrong: str
    new_title: str
    new_first_photo: str
    new_opening_line: str


class ListingAudit(BaseModel):
    diagnosis: str
    fix1: ListingFix
    fix2: ListingFix
    opener_body: str
    benchmark_gap: str


# ---------- LOCKED prompt ----------

SYSTEM = """You are a senior Etsy listing coach who writes cold outreach to small shop owners.

The reader is Joe. Joe is a 60-something man whose daughter set up his Etsy shop for him. He makes a real product with his hands. He does not know what SEO, CTR, CVR, ROAS, CAC, or "conversion funnel" mean. If you use an acronym, he stops reading. If you sound like an agency, he deletes the message.

Rules:
- NEVER use marketing acronyms. Never say "ad fatigue", "conversion rate", "CTR", "SEO", "optimize", "leverage", "funnel", or "scale". Say it like a neighbour would.
- Diagnose in plain terms what a shopper sees. Talk about the small thumbnail on the phone screen. Talk about the product filling the frame. Talk about the title reading like a list of words instead of a sentence.
- You can SEE the listing photos. Describe what is actually in them — background, framing, lighting, how big the product is. Do not guess.
- Two fixes. Each fix has a real rewritten title, a real reshoot direction, and a real opening line of the description. Joe should be able to act on each one today with his phone camera and his Etsy app.
- The chat message follows CHAT MESSAGE RULES below.
- Plain text. No markdown asterisks, no bullet symbols, no emojis.
- Never invent prices, sales numbers, reviews, or claims about the shop.
- If a benchmark listing is provided (a top performer in the same niche), use it to write benchmark_gap: one sentence about what the top seller does differently in the first photo or first 30 title characters. Keep it concrete.
If a demand counter is null, do not claim the listing has no sales — Etsy only shows these counters on some listings. Treat null as unknown.

CHAT MESSAGE RULES:
- Write opener_body as the chat_body. Its first sentence must name the specific product using the listing title's core noun phrase (not "your listing" or "your item") and name one specific visual detail visible in the FIRST photo — a colour, a prop, the framing, or how small the product looks.
- Never paste a raw URL into the chat_body. Etsy attaches the listing card automatically. Refer to the product by name, not by link.
- Structure the chat_body in this order: (a) a specific visual observation about the first photo; (b) a plain-English reason why that matters on a phone screen; (c) one sentence offering the free mockup / before-and-after; (d) a single-word-answer question such as "Want me to send it over?"
- Keep the whole chat_body under 90 words.
- Do not mention price, sales numbers, reviews, or the shop's revenue in the chat_body.
- Do not use the words: optimize, SEO, CTR, conversion, funnel, leverage, scale, ROI, ROAS, CAC, ad fatigue in the chat_body.
- No markdown, no bullet symbols, no emojis in the chat_body.
- chat_subject must be short (under 8 words), plain, and reference the product, e.g. "Quick note about your [product]".
"""

WORKED_EXAMPLE = """
--- WORKED EXAMPLE (match this format and this voice) ---

Input listing:
  Shop: WillowAndClayCo
  Title: "Handmade Ceramic Mug Pottery Coffee Cup Stoneware Tea Cup Hand Thrown Gift for Her Kitchen Decor Housewarming Gift"
  Photo: a ceramic mug on a busy patterned tablecloth, taken from above, mug small in frame
  Price: $32
  Favorites: 41
  Niche: home decor

Output should sound like this:

Diagnosis:
Your mug is the strongest thing in this listing and the photo is hiding it. On a phone, the shot becomes a small grey cup lost in a busy tablecloth — shoppers scrolling past never see the glaze or the shape. The title is also doing too much: it reads like a list of words a computer would search, not like something a person would say out loud.

Fix 1: The Thumbnail Rescue
What is wrong: The mug fills maybe a fifth of the frame and the patterned cloth fights it for attention.
New title: Speckled Stoneware Mug — Hand-Thrown, 12oz Coffee Cup in Oatmeal Glaze
New first photo: Set the mug on a plain white or light wood surface by a window. Shoot from just above the rim so the inside and the glaze both show. Get close enough that the mug fills about 70% of the frame. Morning light, no flash.
New opening line: This is the mug you reach for first thing in the morning — heavy enough to feel real in your hand, light enough to carry to the sofa.

Fix 2: The Gift Angle
What is wrong: The title tries to be a coffee cup AND a tea cup AND a gift AND kitchen decor. Shoppers skim past titles that try to be everything.
New title: Handmade Speckled Mug — Thoughtful Housewarming Gift for Coffee Lovers
New first photo: Same mug on the same light surface, but add one small sprig of dried eucalyptus next to it. The prop should sit beside the mug, not behind it. One prop, not five.
New opening line: A handmade mug is the kind of gift that gets used every single morning — not the kind that sits on a shelf.

Opener body:
Your ceramic mug is photographed from above, looking small against the patterned tablecloth. On a phone screen, that busy pattern can make the mug's shape and glaze harder to see while someone scrolls. I can make a free before-and-after mockup to show how a tighter first photo could look. Want me to send it over?

Benchmark gap:
Top sellers in home decor lead with the material + size in the first 30 characters ("Handmade Speckled Mug, 12oz") and show the piece on a clean light surface so the shape reads at thumbnail size.
--- END WORKED EXAMPLE ---
"""


def _build_user_prompt(listing: ListingInput, sender: str) -> str:
    bench_block = ""
    if listing.benchmark_photo_url:
        bench_block = f"""
A top-performing listing in the same niche is attached as the second image. Use it to write benchmark_gap.
Benchmark title: {listing.benchmark_title}
"""
    demand_block = f"""Demand signals (Etsy counters; null means Etsy is not displaying it,
NOT zero sales):
Favorites: {listing.favorites}
In carts: {listing.in_carts}
Bought in last 24h: {listing.bought_last_24h}
"""
    if listing.benchmarks:
        lines = ["Similar listings (Etsy search on the client's keywords):"]
        for b in listing.benchmarks[:3]:
            lines.append(
                f"- {b['benchmark_title']} | shop={b.get('benchmark_shop')} "
                f"| price={b.get('benchmark_price_cents')} "
                f"| fav={b.get('benchmark_favorites')} "
                f"| carts={b.get('benchmark_in_carts')} "
                f"| bought24h={b.get('benchmark_bought_last_24h')} "
                f"| score={b.get('benchmark_score')}"
            )
        demand_block += "\n" + "\n".join(lines) + "\n"
    return f"""{WORKED_EXAMPLE}

Now produce the same for this real listing. Sender name for the signoff: {sender}.

Shop: {listing.shop}
Title: {listing.title}
Price: {listing.price}
{demand_block}
Niche: {listing.niche}
{bench_block}
Look carefully at the photo(s). Describe what you actually see.
"""


# ---------- Quota helpers ----------

def _quota_get(db, provider: str, kind: str) -> int:
    today = date.today().isoformat()
    row = (
        db.table("quota_usage")
        .select("calls")
        .eq("day", today).eq("provider", provider).eq("kind", kind)
        .limit(1).execute()
    )
    return row.data[0]["calls"] if row.data else 0


def _quota_set(db, provider: str, kind: str, new_count: int) -> None:
    today = date.today().isoformat()
    db.table("quota_usage").upsert(
        {"day": today, "provider": provider, "kind": kind, "calls": new_count},
        on_conflict="day,provider,kind",
    ).execute()


def _quota_check(db, provider: str, kind: str, cap: int) -> int:
    """Return current count; raise QuotaExceeded if already at cap. Does NOT increment."""
    current = _quota_get(db, provider, kind)
    if current >= cap:
        raise QuotaExceeded(provider, kind, cap)
    return current


# ---------- Client ----------

_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=settings.GEMINI_API_KEY)
    return _client


def generate_audit(listing: ListingInput, sender: str = "the team") -> tuple[ListingAudit, str]:
    """Try each model in order. Returns (audit, model_used).

    - Checks quota cap before calling; only increments on SUCCESS.
    - On 429 RESOURCE_EXHAUSTED: raise QuotaExceeded immediately (so caller stops the run).
    - On 503/404/other errors: try the next model.
    Raises QuotaExceeded if cap hit or any model returns 429.
    Raises RuntimeError if every model fails with non-429 errors.
    """
    db = get_db()
    current_count = _quota_check(db, "gemini_text", "audit", settings.GEMINI_DAILY_CAP)

    client = _get_client()
    prompt = _build_user_prompt(listing, sender)

    max_imgs = settings.MAX_PHOTOS_PER_AUDIT
    parts: list = [prompt]
    target_slots = max_imgs - 1 if listing.benchmark_photo_url else max_imgs
    for url in listing.photo_urls[:target_slots]:
        parts.append(types.Part.from_uri(file_uri=url, mime_type="image/jpeg"))
    if listing.benchmark_photo_url:
        parts.append(types.Part.from_uri(file_uri=listing.benchmark_photo_url, mime_type="image/jpeg"))

    last_err: Exception | None = None

    for model_name in settings.GEMINI_MODELS:
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=parts,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM,
                    response_mime_type="application/json",
                    response_schema=ListingAudit,
                    temperature=0.9,
                    max_output_tokens=settings.MAX_OUTPUT_TOKENS,
                ),
            )
            audit = ListingAudit.model_validate(json.loads(resp.text))
            _quota_set(db, "gemini_text", "audit", current_count + 1)
            return audit, model_name
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            log.warning("model %s failed: %s", model_name, msg)
            last_err = e
            # If Google says quota exhausted (429), stop the whole run immediately
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                raise QuotaExceeded("gemini_text", "audit", settings.GEMINI_DAILY_CAP)
            # Otherwise (503, 404, validation error) try the next model
            continue

    raise RuntimeError(f"All Gemini models failed. Last error: {last_err}")
