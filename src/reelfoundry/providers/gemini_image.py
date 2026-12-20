"""Gemini image provider (Nano Banana), via the google-genai Interactions API.

The model ID comes from config/pipeline.yaml (`models.image`); nothing here hardcodes one.
Docs checked 2026-12: `client.interactions.create(model, input=[text, image...],
response_format={"type": "image", "aspect_ratio", "image_size", "mime_type"})`, result in
`interaction.output_image.data` (base64).
"""

from __future__ import annotations

import base64
import io
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

REQUEST_ATTEMPTS = 4  # original request + 3 retries on 5xx (never on 429, see below)
REQUEST_TIMEOUT_MS = 180_000  # one image can take a minute; never wait forever


class ImageGenError(RuntimeError):
    pass


class ImageProvider(Protocol):
    model: str

    def generate(self, prompt: str, refs: list[Path], aspect_ratio: str, image_size: str) -> bytes:
        """Return PNG bytes for the prompt, conditioned on the reference images."""


def _make_client(timeout_ms: int | None = None):
    import os

    from google import genai

    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        raise ImageGenError(
            "GEMINI_API_KEY is not set: add it to .env (get one at "
            "https://aistudio.google.com/apikey). No request was sent, nothing was charged."
        )
    # v1beta: PNG output (response_format.mime_type) is not available on v1 (JPEG only).
    # No SDK retry on 429: it honours Retry-After, which for a daily quota (e.g. a Free Tier
    # key with an image limit of 0) means sleeping silently for hours. Fail fast instead.
    return genai.Client(  # key from GEMINI_API_KEY
        http_options={
            "api_version": "v1beta",
            "timeout": timeout_ms or REQUEST_TIMEOUT_MS,
            "retry_options": {
                "attempts": REQUEST_ATTEMPTS,
                "max_delay": 20,
                "http_status_codes": [500, 502, 503, 504],
            },
        }
    )


def is_quota_error(e: Exception) -> bool:
    return "429" in str(e) or "Free Tier" in str(e) or "RateLimit" in type(e).__name__


def quota_hint(e: Exception) -> str:
    if not is_quota_error(e):
        return ""
    return (
        " — rate limit or quota. If it says 'Free Tier', enable billing for this key's "
        "project at https://aistudio.google.com (image and video models need a paid tier). "
        "Nothing was charged."
    )


def _mime(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "image/png"


class GeminiImageProvider:
    def __init__(self, model: str, client=None):
        if not model:
            raise ImageGenError("models.image is not set in config/pipeline.yaml")
        self.model = model
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = _make_client()
        return self._client

    def generate(self, prompt: str, refs: list[Path], aspect_ratio: str, image_size: str) -> bytes:
        parts: list[dict] = [{"type": "text", "text": prompt}]
        for r in refs:
            parts.append(
                {
                    "type": "image",
                    "data": base64.b64encode(Path(r).read_bytes()).decode(),
                    "mime_type": _mime(Path(r)),
                }
            )
        client = self.client  # outside the try: setup errors (no API key) surface as-is
        try:
            interaction = client.interactions.create(
                model=self.model,
                input=parts,
                response_format={
                    "type": "image",
                    "aspect_ratio": aspect_ratio,
                    "image_size": image_size,
                    "mime_type": "image/png",
                },
            )
        except Exception as e:  # SDK errors carry no secrets; keep the message short
            hint = quota_hint(e)
            raise ImageGenError(
                f"{self.model}: request failed: {type(e).__name__}: {e}{hint}"
            ) from e
        img = getattr(interaction, "output_image", None)
        if img is None or not img.data:
            why = (getattr(interaction, "output_text", None) or "").strip()
            status = getattr(interaction, "status", "?")
            raise ImageGenError(
                f"{self.model} returned no image (status {status})" + (f": {why}" if why else "")
            )
        return _as_png(base64.b64decode(img.data))


def _as_png(data: bytes) -> bytes:
    """Downstream files are .png; convert if the API returned another format."""
    if data.startswith(b"\x89PNG"):
        return data
    from PIL import Image

    buf = io.BytesIO()
    Image.open(io.BytesIO(data)).save(buf, "PNG")
    return buf.getvalue()


@dataclass
class FakeImageProvider:
    """Records calls and returns a small solid-colour PNG. For tests and dry runs."""

    model: str = "fake-image"
    calls: list[dict] = field(default_factory=list)

    def generate(self, prompt: str, refs: list[Path], aspect_ratio: str, image_size: str) -> bytes:
        self.calls.append(
            {"prompt": prompt, "refs": list(refs), "aspect_ratio": aspect_ratio, "size": image_size}
        )
        from PIL import Image

        w, h = (int(x) for x in aspect_ratio.split(":"))
        buf = io.BytesIO()
        Image.new("RGB", (w * 16, h * 16), (len(self.calls) * 40 % 255, 120, 180)).save(buf, "PNG")
        return buf.getvalue()
