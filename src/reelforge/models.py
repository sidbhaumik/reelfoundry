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


class Revision(BaseModel):
    at: datetime = Field(default_factory=now)
    notes: str
    shots: list[str]
    version: int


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
