"""Lazy mockup generation for the [🎨 Generate Mockup] button.

Tries gemini-2.5-flash-image first. On 429/403 (free-tier quota unavailable),
falls back to a text-only 'Recommended Thumbnail Layout Blueprint' — stored in
audits.mockup_text_spec with mockup_mode='text_spec' so the /a/<slug> page can
render it without an image.

Never raises for quota reasons — always returns a result the caller can store.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from google import genai
from google.genai import types

from app.config import settings
from app.db.client import get_db
from app.core.quota import check_and_increment, QuotaExceeded

log = logging.getLogger(__name__)


@dataclass
class MockupResult:
    mode: str                 # 'image' or 'text_spec'
    image_url: str | None     # set when mode == 'image'
    text_spec: str | None     # set when mode == 'text_spec'


_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=settings.GEMINI_API_KEY)
    return _client


def _image_prompt(audit: dict, listing_title: str) -> str:
    """Build the image-edit prompt from the audit's fix1 photo direction."""
    direction = audit.get("fix1_new_photo") or ""
    return (
        "Edit the supplied product photo to improve the e-commerce thumbnail. "
        f"Direction from the audit: {direction}. "
        "Preserve the exact product design, colour, and proportions — do not "
        "alter or invent product details. Keep the product as the clear subject, "
        "fill roughly 70% of the frame, use soft natural light. "
        f"Product title for context: {listing_title}."
    )


def _text_spec_prompt(audit: dict, listing_title: str) -> str:
    direction = audit.get("fix1_new_photo") or ""
    return (
        "Write a short 'Recommended Thumbnail Layout Blueprint' (4-6 lines, plain text) "
        "for an Etsy seller to reshoot their product photo. Use this direction as "
        f"the basis: {direction}. Product: {listing_title}. "
        "Cover framing, lighting, background, and one prop suggestion. No markdown."
    )


def generate_mockup(listing_uuid: str, listing_title: str, primary_photo_url: str) -> MockupResult:
    """Generate (or text-spec fallback) a mockup for one listing.

    Caller is responsible for:
      - checking regenerated_count < 2 before calling
      - storing the result on audits (after_image_url / mockup_mode / mockup_text_spec)

    Raises QuotaExceeded if the daily image cap is hit (caller should show_alert).
    """
    db = get_db()
    audit_row = db.table("audits").select("*").eq("listing_id", listing_uuid).single().execute()
    if not audit_row.data:
        raise RuntimeError(f"No audit for listing {listing_uuid}")
    audit = audit_row.data

    # Quota check BEFORE any model call. Raises QuotaExceeded if at cap.
    check_and_increment(db, "gemini_image", "mockup")

    client = _get_client()

    # 1) Try image generation
    try:
        resp = client.models.generate_content(
            model=settings.GEMINI_IMAGE_MODEL,
            contents=[
                _image_prompt(audit, listing_title),
                types.Part.from_uri(file_uri=primary_photo_url, mime_type="image/jpeg"),
            ],
            config=types.GenerateContentConfig(
                response_modalities=["IMAGE"],
            ),
        )
        # The SDK returns inline image bytes in resp.candidates[0].content.parts.
        # For Phase 1 we do not upload to Supabase Storage yet — we return the
        # first image part's inline data as a data URI. (Storage upload is a
        # later step; see NOTE at bottom.)
        image_part = None
        for cand in (resp.candidates or []):
            for part in (cand.content.parts or []):
                if getattr(part, "inline_data", None):
                    image_part = part
                    break
            if image_part:
                break
        if image_part is None:
            raise RuntimeError("Image model returned no image part")

        # NOTE: Phase 1 returns bytes; caller can persist to Supabase Storage
        # and put the public URL in after_image_url. For now we signal 'image'
        # and let the caller decide. To keep this file self-contained, we
        # write to Supabase Storage here if configured.
        b64 = image_part.inline_data.data
        mime = image_part.inline_data.mime_type or "image/png"
        # Lazy import so a missing bucket doesn't break boot.
        try:
            from app.core.storage import upload_bytes
            url = upload_bytes(f"mockups/{listing_uuid}.png", b64, mime)
            return MockupResult(mode="image", image_url=url, text_spec=None)
        except Exception as e:  # noqa: BLE001
            log.warning("Storage upload failed, falling back to text_spec: %s", e)
            # fall through to text spec

    except Exception as e:  # noqa: BLE001
        msg = str(e).lower()
        is_quota = "429" in msg or "resource_exhausted" in msg or "403" in msg or "permission" in msg
        log.warning("Image gen failed (%s) — falling back to text_spec", e)
        if not is_quota:
            # Non-quota failure: still fall back, but log louder.
            log.exception("Unexpected image-gen failure")

    # 2) Fallback: text-only blueprint
    try:
        resp = client.models.generate_content(
            model=settings.GEMINI_MODELS[0],   # cheap text model
            contents=[_text_spec_prompt(audit, listing_title)],
            config=types.GenerateContentConfig(
                max_output_tokens=settings.MAX_OUTPUT_TOKENS,
                temperature=0.7,
            ),
        )
        spec = (resp.text or "").strip()
        return MockupResult(mode="text_spec", image_url=None, text_spec=spec)
    except Exception as e:  # noqa: BLE001
        log.exception("Text-spec fallback also failed: %s", e)
        # Last resort — a deterministic template so the workflow never stalls.
        direction = audit.get("fix1_new_photo") or "reshoot on a clean light background, product fills ~70% of frame"
        spec = f"Recommended Thumbnail Layout:\n- Framing: {direction}\n- Lighting: soft daylight, no flash\n- Background: plain light surface\n- Prop: one small complementary item beside the product"
        return MockupResult(mode="text_spec", image_url=None, text_spec=spec)
