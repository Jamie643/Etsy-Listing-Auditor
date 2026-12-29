"""Supabase Storage upload helper for mockup images.

Used by app.core.image_gen.generate_mockup() to persist the image returned
by gemini-2.5-flash-image and return a public URL.

Bucket: `mockups` (public). Object path: mockups/{listing_uuid}.png
"""

from __future__ import annotations

import base64
import logging

from app.db.client import get_db

log = logging.getLogger(__name__)

BUCKET = "mockups"


def upload_bytes(path: str, data_b64: str, mime: str = "image/png") -> str:
    """Upload base64-encoded image bytes to Supabase Storage and return public URL.

    path: object path inside the bucket, e.g. "mockups/<uuid>.png"
          (note: image_gen already passes "mockups/{uuid}.png" — strip that prefix
          so we don't double it)
    data_b64: base64 string (no data: prefix) OR raw bytes-as-str from SDK
    mime: mime type
    """
    db = get_db()

    # Normalise path: image_gen passes "mockups/<uuid>.png", bucket is already "mockups".
    object_path = path
    if object_path.startswith(f"{BUCKET}/"):
        object_path = object_path[len(BUCKET) + 1:]

    # SDK may hand us base64 string OR raw bytes. Handle both.
    if isinstance(data_b64, (bytes, bytearray)):
        raw = bytes(data_b64)
    else:
        # Some google-genai versions return base64; try to decode, else treat as latin-1
        try:
            raw = base64.b64decode(data_b64)
        except Exception:
            raw = data_b64.encode("latin-1", errors="ignore")

    try:
        db.storage.from_(BUCKET).upload(
            path=object_path,
            file=raw,
            file_options={"content-type": mime, "upsert": "true"},
        )
    except Exception as e:  # noqa: BLE001
        log.warning("storage upload failed for %s: %s", object_path, e)
        raise

    public_url = db.storage.from_(BUCKET).get_public_url(object_path)
    log.info("mockup uploaded: %s", public_url)
    return public_url
