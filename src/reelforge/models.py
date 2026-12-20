"""Pydantic data models shared by every agent and the orchestrator."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator


def now() -> datetime:
    return datetime.now(UTC)


class Stage(StrEnum):
    DRAFT = "DRAFT"
    NEEDS_INPUT = "NEEDS_INPUT"
    STORYBOARD_READY = "STORYBOARD_READY"  # waiting at gate 1
    STORYBOARD_APPROVED = "STORYBOARD_APPROVED"
    CHARACTERS_READY = "CHARACTERS_READY"  # waiting at gate 2
    CHARACTERS_APPROVED = "CHARACTERS_APPROVED"
    SHOTS_READY = "SHOTS_READY"
    CLIPS_READY = "CLIPS_READY"
    IN_REVIEW = "IN_REVIEW"  # waiting at gate 3
    FINAL = "FINAL"


GATES: dict[Stage, tuple[str, Stage]] = {
    Stage.STORYBOARD_READY: ("gate1_storyboard", Stage.STORYBOARD_APPROVED),
    Stage.CHARACTERS_READY: ("gate2_characters", Stage.CHARACTERS_APPROVED),
    Stage.IN_REVIEW: ("gate3_final_cut", Stage.FINAL),
}


# ---------- Brief ----------


class CharacterRef(BaseModel):
    name: str
    role: str = ""
    look: str = ""

    @property
    def slug(self) -> str:
        return self.name.strip().lower().replace(" ", "-")


class Brief(BaseModel):
    title: str
    characters: list[CharacterRef] = Field(min_length=1)
    length_sec: int = Field(ge=5, le=90)
    genre: str
    goal: str
    story: str
    tone: str | None = None
    dialogue: str | None = None
    sound: str | None = None
    must_have: list[str] = []
    avoid: list[str] = []


# ---------- Storyboard ----------


class SpokenLine(BaseModel):
    speaker: str
    text: str
    delivery: str = ""
    voice: str = ""
    start_sec: float = 0.5
    narrator: bool = False


class Shot(BaseModel):
    id: str
    duration_sec: int
    characters: list[str]
    setting: str
    action: str
    camera: str
    mood: str
    image_prompt: str
    motion_prompt: str
    lines: list[SpokenLine] = []
    sfx: list[str] = []
    ambience: str | None = None
    caption: str | None = None
    hook: str | None = None  # shot_01 only: what lands in the first seconds

    @field_validator("id")
    @classmethod
    def _id_format(cls, v: str) -> str:
        if not (v.startswith("shot_") and v[5:].isdigit()):
            raise ValueError("shot id must look like shot_01")
        return v


class Storyboard(BaseModel):
    title: str
    logline: str
    total_sec: int
    beats: list[str] = []
    shots: list[Shot] = Field(min_length=1)


# ---------- State ----------

ShotStatus = Literal["PENDING", "IMAGE_DONE", "CLIP_DONE", "FAILED"]


class CostEntry(BaseModel):
    at: datetime = Field(default_factory=now)
    agent: str
    item: str
    usd: float


RedoLevel = Literal["edit", "clip", "keyframe", "storyboard"]
REDO_ORDER: dict[str, int] = {"edit": 0, "clip": 1, "keyframe": 2, "storyboard": 3}


class ShotRedo(BaseModel):
    shot_id: str = Field(description='e.g. "shot_03"')
    level: RedoLevel = Field(
        description="smallest redo that fixes it: edit (trim/caption/music), clip (new video "
        "from the same keyframe), keyframe (new picture, then new video), storyboard "
        "(the shot's story, lines or characters must change)"
    )
    note: str = Field(description="the part of the reviewer's notes that applies to this shot")


class ReviewPlan(BaseModel):
    """Gate-3 notes mapped to the smallest redo per shot (Claude's output)."""

    shots: list[ShotRedo] = Field(
        default_factory=list, description="only shots that need a new keyframe, clip or story"
    )
    edit_note: str = Field("", description="notes for the editor: pacing, trims, music, captions")
    summary: str = Field("", description="one sentence: what will be redone and why")


class Revision(BaseModel):
    at: datetime = Field(default_factory=now)
    notes: str
    shots: list[str]  # shots that get a new keyframe and/or clip
    version: int
    levels: dict[str, str] = {}  # shot id -> clip | keyframe | storyboard
    shot_notes: dict[str, str] = {}  # shot id -> the part of the notes for that shot
    source: str = "regex"  # claude | regex (fallback)
    est_cost_usd: float = 0.0


class StoryState(BaseModel):
    story: str
    stage: Stage = Stage.DRAFT
    dry_run: bool = True
    approvals: dict[str, datetime] = {}
    shots: dict[str, ShotStatus] = {}
    reel_version: int = 0
    revisions: list[Revision] = []
    cost_usd: float = 0.0
    cost_log: list[CostEntry] = []
    interactions: dict[str, str] = {}  # shot id -> video interaction ID (for later edits)
    history: list[str] = []
    updated_at: datetime = Field(default_factory=now)

    def log(self, msg: str) -> None:
        self.history.append(f"{now().isoformat(timespec='seconds')} {msg}")

    def add_cost(self, agent: str, item: str, usd: float) -> None:
        self.cost_log.append(CostEntry(agent=agent, item=item, usd=usd))
        self.cost_usd = round(self.cost_usd + usd, 4)


# ---------- Edit Decision List (Editor → FFmpeg renderer) ----------


class EdlClip(BaseModel):
    shot_id: str
    in_sec: float = Field(ge=0, description="trim start, in the clip's own time")
    out_sec: float = Field(gt=0, description="trim end, in the clip's own time")
    transition: Literal["cut", "crossfade"] = Field(
        "cut", description="how this clip joins the NEXT one (the last clip must be cut)"
    )
    transition_sec: float = Field(0, ge=0, description="crossfade length; 0 for a cut")


class EdlCaption(BaseModel):
    shot_id: str
    text: str = Field(description="verbatim storyboard line text or shot caption")
    start_sec: float = Field(ge=0, description="in the clip's own (untrimmed) time")
    end_sec: float = Field(gt=0, description="in the clip's own (untrimmed) time")


class EdlMusic(BaseModel):
    track: str = Field(description="file name in the music library")
    start_offset_sec: float = Field(0, ge=0, description="where in the track to start")
    gain_db: float = Field(-18, description="music bed level before ducking")


class EdlDraft(BaseModel):
    """What the Editor decides; code checks it and the renderer turns it into FFmpeg."""

    clips: list[EdlClip] = Field(min_length=1)
    captions: list[EdlCaption] = []
    music: EdlMusic | None = None
    notes: str = ""


class Edl(EdlDraft):
    version: int
    source: Literal["claude", "default"] = "claude"
