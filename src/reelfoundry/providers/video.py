"""Video providers: Gemini Omni Flash (default) behind one interface, plus fakes for tests.

Docs checked 2026-12 (aistudio.google.com/docs/omni):
- `client.interactions.create(model, input=[image parts..., text], response_format={"type":
  "video", "aspect_ratio": "9:16", "resolution": "720p", "duration": "4s"})`, synchronous;
  the clip is base64 in `interaction.output_video.data`, the ID in `interaction.id`.
- Duration 3-15 whole seconds; aspect 9:16 or 16:9; up to 6 reference images.
- There is no role field for images: the model infers first frame vs. reference from the
  prompt text, so the prompt says which image is which.
- Audio is always generated; it is steered (and music excluded) only through the prompt.
- Veo 3.1 on the Gemini API was shut down on 2026-10-22, so Omni is the only provider here.

Transcription (for picking the dialogue take): a cheap Gemini text model with video input,
`input=[text, {"type": "video", "data": b64, "mime_type": "video/mp4"}]`.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from reelfoundry.providers import gemini_image
from reelfoundry.providers.gemini_image import _mime, is_quota_error, quota_hint

VIDEO_TIMEOUT_MS = 600_000  # one clip can take several minutes; never wait forever


class VideoGenError(RuntimeError):
    pass


class VideoBlocked(VideoGenError):
    """No clip came back (most likely a safety filter). Retry with a softer prompt."""


class VideoQuotaError(VideoGenError):
    """429 / Free Tier: retrying or falling back would hide a billing problem, so stop."""


@dataclass
class VideoResult:
    data: bytes  # mp4
    interaction_id: str = ""


class VideoProvider(Protocol):
    model: str

    def generate(
        self,
        prompt: str,
        first_frame: Path,
        refs: list[Path],
        aspect_ratio: str,
        duration_sec: int,
        resolution: str,
    ) -> VideoResult:
        """Return an mp4 that starts on first_frame, conditioned on the reference images."""


class Transcriber(Protocol):
    model: str

    def transcribe(self, clip: Path) -> str:
        """Return the words spoken in the clip."""


def _image_part(path: Path) -> dict:
    data = base64.b64encode(Path(path).read_bytes()).decode()
    return {"type": "image", "data": data, "mime_type": _mime(Path(path))}


class OmniVideoProvider:
    def __init__(self, model: str, client=None):
        if not model:
            raise VideoGenError("models.video is not set in config/pipeline.yaml")
        self.model = model
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = gemini_image._make_client(VIDEO_TIMEOUT_MS)
        return self._client

    def generate(self, prompt, first_frame, refs, aspect_ratio, duration_sec, resolution):
        parts = [_image_part(first_frame), *(_image_part(r) for r in refs)]
        parts.append({"type": "text", "text": prompt})
        client = self.client  # outside the try: setup errors (no API key) surface as-is
        try:
            interaction = client.interactions.create(
                model=self.model,
                input=parts,
                response_format={
                    "type": "video",
                    "aspect_ratio": aspect_ratio,
                    "resolution": resolution,
                    "duration": f"{int(duration_sec)}s",
                },
            )
        except Exception as e:
            msg = f"{self.model}: request failed: {type(e).__name__}: {e}"
            if is_quota_error(e):
                raise VideoQuotaError(msg + quota_hint(e)) from e
            if "safety" in str(e).lower() or "blocked" in str(e).lower():
                raise VideoBlocked(msg) from e
            raise VideoGenError(msg) from e
        video = getattr(interaction, "output_video", None)
        if video is None or not getattr(video, "data", None):
            why = (getattr(interaction, "output_text", None) or "").strip()
            status = getattr(interaction, "status", "?")
            raise VideoBlocked(
                f"{self.model} returned no video (status {status})" + (f": {why}" if why else "")
            )
        return VideoResult(base64.b64decode(video.data), str(getattr(interaction, "id", "") or ""))


TRANSCRIBE_PROMPT = (
    "Transcribe every word spoken in this clip, exactly as heard, as plain text on one line. "
    "No speaker names, timestamps or descriptions of sounds. If nobody speaks, answer: (none)"
)


class GeminiTranscriber:
    def __init__(self, model: str, client=None):
        if not model:
            raise VideoGenError("models.transcribe is not set in config/pipeline.yaml")
        self.model = model
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = gemini_image._make_client()
        return self._client

    def transcribe(self, clip: Path) -> str:
        data = base64.b64encode(Path(clip).read_bytes()).decode()
        client = self.client
        try:
            interaction = client.interactions.create(
                model=self.model,
                input=[
                    {"type": "text", "text": TRANSCRIBE_PROMPT},
                    {"type": "video", "data": data, "mime_type": "video/mp4"},
                ],
            )
        except Exception as e:
            raise VideoGenError(
                f"{self.model}: transcription failed: {type(e).__name__}: {e}"
            ) from e
        text = (getattr(interaction, "output_text", None) or "").strip()
        return "" if text.lower() == "(none)" else text


@dataclass
class FakeVideoProvider:
    """Records calls and returns tiny fake mp4 bytes. `block` makes the first N calls fail."""

    model: str = "fake-video"
    block: int = 0
    calls: list[dict] = field(default_factory=list)

    def generate(self, prompt, first_frame, refs, aspect_ratio, duration_sec, resolution):
        self.calls.append(
            {
                "prompt": prompt,
                "first_frame": Path(first_frame),
                "refs": list(refs),
                "aspect_ratio": aspect_ratio,
                "duration": duration_sec,
                "resolution": resolution,
            }
        )
        if len(self.calls) <= self.block:
            raise VideoBlocked("fake: blocked")
        n = len(self.calls)
        return VideoResult(f"FAKE MP4 {n}".encode(), interaction_id=f"v1_fake_{n}")


@dataclass
class FakeTranscriber:
    """Returns transcripts in order (one per call)."""

    texts: list[str] = field(default_factory=list)
    model: str = "fake-transcribe"
    calls: list[Path] = field(default_factory=list)

    def transcribe(self, clip: Path) -> str:
        self.calls.append(Path(clip))
        return self.texts[len(self.calls) - 1] if len(self.calls) <= len(self.texts) else ""
