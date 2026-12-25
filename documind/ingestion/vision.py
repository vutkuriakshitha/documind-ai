"""Figure descriptions from a vision model (used only when an API key is configured)."""

from __future__ import annotations

import base64
import io
import logging

from PIL import Image

from ..llm import get_client

log = logging.getLogger(__name__)

FIGURE_PROMPT = (
    "You are indexing a figure from a document so it can be found by semantic search and "
    "used to answer questions. Describe it factually in under 180 words: what kind of visual it "
    "is (chart, diagram, photo, table image, scan...), its title and axis labels, the key data "
    "values, trends or relationships it shows, and any text it contains. Do not speculate "
    "beyond what is visible.{context}"
)


def _to_png_b64(image_bytes: bytes, max_side: int = 1568) -> str:
    img = Image.open(io.BytesIO(image_bytes))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.standard_b64encode(buf.getvalue()).decode()


def caption_figure(image_bytes: bytes, model: str, context: str | None = None) -> str | None:
    """Return a text description of the image, or None if vision is unavailable or fails."""
    client = get_client()
    if client is None:
        return None
    ctx = f"\nNearby document text for context: {context[:600]}" if context else ""
    try:
        response = client.messages.create(
            model=model,
            max_tokens=2000,
            output_config={"effort": "low"},
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": "image/png", "data": _to_png_b64(image_bytes)},
                        },
                        {"type": "text", "text": FIGURE_PROMPT.format(context=ctx)},
                    ],
                }
            ],
        )
    except Exception as exc:  # network errors, auth errors, rate limits
        log.warning("Figure captioning failed: %s", exc)
        return None
    if response.stop_reason == "refusal":
        return None
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    return text or None
