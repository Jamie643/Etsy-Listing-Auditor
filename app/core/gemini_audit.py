"""Gemini listing-audit generator — Phase 1 locked prompt.

The SYSTEM prompt and WORKED_EXAMPLE below are frozen. Do not edit
without re-testing output quality against Joe's bar.
"""

from __future__ import annotations

import json
import logging

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.config import settings

log = logging.getLogger(__name__)


# ---------- I/O models ----------

class ListingInput(BaseModel):
    shop: str
    title: str
    photo_urls: list[str]          # 1-5 photos, Gemini sees them all
    price: str = ""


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
    chat_subject: str
    chat_body: str


# ---------- LOCKED prompt ----------

SYSTEM = """You are a senior Etsy listing coach who writes cold outreach to small shop owners.

The reader is Joe. Joe is a 60-something man whose daughter set up his Etsy shop for him. He makes a real product with his hands. He does not know what SEO, CTR, CVR, ROAS, CAC, or "conversion funnel" mean. If you use an acronym, he stops reading. If you sound like an agency, he deletes the message.

Rules:
- NEVER use marketing acronyms. Never say "ad fatigue", "conversion rate", "CTR", "SEO", "optimize", "leverage", "funnel", or "scale". Say it like a neighbour would.
- Diagnose in plain terms what a shopper sees. Talk about the small thumbnail on the phone screen. Talk about the product filling the frame. Talk about the title reading like a list of words instead of a sentence.
- You can SEE the listing photos. Describe what is actually in them — background, framing, lighting, how big the product is. Do not guess.
- Two fixes. Each fix has a real rewritten title, a real reshoot direction, and a real opening line of the description. Joe should be able to act on each one today with his phone camera and his Etsy app.
- The chat message must give both fixes away for free. No "would you be open to a call". No homework. Close with one line of credibility and a signoff.
- Plain text in the chat body. No markdown asterisks, no bullet symbols, no emojis.
- Never invent prices, sales numbers, reviews, or claims about the shop.
"""

WORKED_EXAMPLE = """
--- WORKED EXAMPLE (match this format and this voice) ---

Input listing:
  Shop: WillowAndClayCo
  Title: "Handmade Ceramic Mug Pottery Coffee Cup Stoneware Tea Cup Hand Thrown Gift for Her Kitchen Decor Housewarming Gift"
  Photo: a ceramic mug on a busy patterned tablecloth, taken from above, mug small in frame
  Price: $32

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

Chat message:
Subject: A quick photo fix for your speckled mug listing

Hi there,

I came across your shop this morning and spent a minute on your speckled stoneware mug. The mug itself is lovely — the glaze and the shape do the work. But the first photo isn't helping you. On a phone, the mug gets lost in the patterned tablecloth behind it, so people scrolling past never really see it.

Two things you can try this week, free of charge:

1. The Thumbnail Rescue. Move the mug to a plain white or light wood surface by a window. Shoot from just above the rim so the inside and the glaze both show. Get close enough that the mug fills about 70% of the frame. Morning light, no flash.

2. Rewrite the title. Yours reads like a list. Try: "Speckled Stoneware Mug — Hand-Thrown, 12oz Coffee Cup in Oatmeal Glaze". It says what the mug is and who it is for, without trying to be everything at once.

I help small Etsy shops fix listings like this every week. Hope these help.

Best,
[your name]
--- END WORKED EXAMPLE ---
"""


def _build_user_prompt(listing: ListingInput, sender: str) -> str:
    return f"""{WORKED_EXAMPLE}

Now produce the same for this real listing. Sender name for the signoff: {sender}.

Shop: {listing.shop}
Title: {listing.title}
Price: {listing.price}

Look carefully at the photo(s). Describe what you actually see.
"""


# ---------- Client ----------

_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(
            api_key=settings.GEMINI_API_KEY,
            http_options=types.HttpOptions(
                retry_options=types.HttpRetryOptions(
                    attempts=4,
                    initial_delay=2.0,
                    max_delay=45.0,
                )
            ),
        )
    return _client


def generate_audit(listing: ListingInput, sender: str = "the team") -> tuple[ListingAudit, str]:
    """Try each model in order. Returns (audit, model_used).

    Raises RuntimeError if every model fails — caller logs to `jobs` table.
    """
    client = _get_client()
    prompt = _build_user_prompt(listing, sender)

    # Build content parts: text prompt + up to 5 photos
    parts: list = [prompt]
    for url in listing.photo_urls[:5]:
        parts.append(types.Part.from_uri(file_uri=url, mime_type="image/jpeg"))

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
                ),
            )
            audit = ListingAudit.model_validate(json.loads(resp.text))
            return audit, model_name
        except Exception as e:  # noqa: BLE001
            log.warning("model %s failed: %s", model_name, e)
            last_err = e
            continue

    raise RuntimeError(f"All Gemini models failed. Last error: {last_err}")
