# Spec — Story-to-Reel Agent Pipeline

## Goal
Write a short brief → get a polished, voiced, captioned Instagram reel with consistent
characters, while spending money only after the cheap decisions are approved.

## Stages and agents

### Intake — `studio/00_draft_storyboard/<story>/brief.md`
User copies `templates/brief_template.md`. Required: title, characters, reel length, genre,
goal, story idea. Agent 1 validates the brief first; if fields are missing it writes
`questions.md` next to the brief and stops (state = `NEEDS_INPUT`).

### Agent 1 — Story Director (Claude, Agent SDK)
Input: brief + character library. Output in `01_polished_storyboard/<story>/`:
- `storyboard.md` — human-readable: logline, beat sheet (hook in first 2s, build, payoff,
  loop/CTA), shot table
- `shots.json` — machine-readable list of `Shot`
Rules: shot count = reel length ÷ clip length (default 10s, allowed 3–15s, see config; durations in whole seconds), first shot is the hook,
every shot names its characters, camera, action, mood, and duration.

**Audio spec per shot (this is what the video model voices from):**
- Each spoken line: speaker, exact words in quotes, delivery (e.g. "whispered, panicked"),
  on-screen or narrator. Lines must fit inside the shot: ≤ ~2.5 words/sec, leave ~0.5s
  silence at both ends so cuts don't clip words.
- No line may cross a shot boundary (each clip is generated separately).
- Speaker voice description is copied from `studio/characters/<name>/description.md`
  ("Voice" section) word-for-word into every shot, so the voice stays as similar as possible.
- SFX and ambience listed explicitly; always "no background music".
- `storyboard.md` shows a readable script column so the user approves the words at Gate 1.
→ **GATE 1** (`reel approve <story>`)

### Agent 2 — Art Director (Gemini image)
1. Characters: for each character, reuse `studio/characters/<name>/sheet.png` if it exists;
   otherwise generate a turnaround sheet (front, ¾, side, 3 expressions) from the description
   + `studio/characters/style_guide.md`. → **GATE 2**
2. Shots: one keyframe per shot, 9:16, with character sheets + style guide passed as reference
   images. Up to N variants per shot (config); pick best by a Claude vision check against
   the shot description, keep the others in `variants/`.

### Agent 3 — Animator (Gemini Omni Flash)
(Veo 3.1 was the planned alternate, but it was shut down on the Gemini API on 2026-10-22.)
For each shot: generate a clip from the shot keyframe (first frame) plus character sheets as
reference images (≤ 5 total), the shot's action + camera move, 9:16, duration from shots.json.
**Continuity:** comes from the keyframes (each one is drawn with the previous shot's
keyframe as a reference) plus the same character sheets and voice descriptions in every
call. Omni's extend feature (`previous_interaction_id`) only continues the *same* clip, so it
is not used to chain separate shots.
Cache by content hash and keep the provider's interaction ID in state.json for later edits. **Audio mode `native` (default):** the prompt includes the
shot's dialogue in quotes with speaker voice + delivery, SFX, ambience, and "no music".
Mode `elevenlabs`: generate the clip with ambience/SFX only (or silent). Output
`02_shots/<story>/clips/shot_XX.mp4`. Failed/blocked generations retry ≤ 2 with a softened
prompt, then mark the shot `FAILED` and fall back to a Ken Burns pan of the still image.

### Agent 4 — Editor (Claude decides, FFmpeg renders)
1. Audio by mode:
   - `native` (default): keep each clip's own audio; trims avoid cutting mid-word
     (use the storyboard's line timing); loudness-normalise all clips (FFmpeg `loudnorm`,
     target ≈ -14 LUFS) so voices don't jump in volume between shots.
   - `elevenlabs`: generate VO per line with ElevenLabs (voice IDs in config) and place it.
   - `hybrid`: video model for on-screen character dialogue + SFX, ElevenLabs for a narrator
     that runs across cuts.
2. Claude writes `edl.json`: clip order, in/out trims, transitions (cut / crossfade ≤ 0.3s),
   VO placement (non-native modes), music track + ducking under speech, caption text + timing
   (taken from the storyboard's lines, not transcribed), loop-friendly last frame.
3. FFmpeg renders `03_review/<story>/reel_vN.mp4` (1080×1920, 30fps, H.264, AAC, ≤ 90s)
   plus `reel_vN_contact_sheet.png` for quick review.
→ **GATE 3**: `reel approve` moves the story to `04_final_cut/`; `reel reject --notes "..."`
makes Claude map notes to affected shots/stages and re-runs only those.

## Data models (pydantic, abbreviated)
```python
class Brief(BaseModel):
    title: str
    characters: list[CharacterRef]
    length_sec: int  # 10–90
    genre: str
    goal: str
    story: str
    tone: str | None = None
    language: str = "English"
    dialogue: bool = True
    must_have: list[str] = []
    avoid: list[str] = []


class Shot(BaseModel):
    id: str  # "shot_01"
    duration_sec: float
    characters: list[str]
    setting: str
    action: str
    camera: str  # e.g. "slow push-in", "static wide", "whip pan left"
    mood: str
    image_prompt: str
    motion_prompt: str
    lines: list[
        SpokenLine
    ] = []  # speaker, text (verbatim), delivery, voice, start_sec, narrator: bool
    sfx: list[str] = []  # e.g. "paddle splashes", "distant gull"
    ambience: str | None = None  # e.g. "quiet kitchen hum"
    caption: str | None = None
    status: Literal["PENDING", "IMAGE_DONE", "CLIP_DONE", "FAILED"] = "PENDING"


class StoryState(BaseModel):
    story: str
    stage: Literal[
        "DRAFT",
        "NEEDS_INPUT",
        "STORYBOARD_READY",
        "CHARACTERS_READY",
        "SHOTS_READY",
        "CLIPS_READY",
        "IN_REVIEW",
        "FINAL",
    ]
    approvals: dict[str, datetime]  # gate1, gate2, gate3
    shots: dict[str, Literal[...]]
    revisions: list[Revision]
    cost_usd: float
    cost_log: list[CostEntry]
```

## Folder rules (as built in Phase 1)
- Each stage writes its outputs to its own folder: `00` brief (+ questions.md),
  `01` storyboard.md + shots.json, `02` characters/, shot_XX.png and clips/, `03` reel_vN.mp4
  + edl_vN.json, `04` final reel + storyboard + summary.md. Nothing is moved, so earlier
  stages stay intact for review.
- State lives in `studio/_state/<story>.json` (stage, approvals, per-shot status, versions,
  costs, history).
- `studio/characters/` is shared across stories: sheets approved at Gate 2 in a real run are
  promoted there so each recurring character is drawn once and reused. Dry-run placeholders are
  never promoted.

## Costs (planning numbers — verify against current pricing)
Images are cheap. Video dominates. Gemini Omni 1.2 Flash is about $0.07/s at 720p with audio
included (Veo 3.1 Fast ≈ $0.10/s, Veo 3.1 ≈ $0.40/s). A 24s reel ≈ $1.70 per full pass on
Omni; a 45s reel ≈ $3.20. Budget 3× for retries and variants. Default `budget_usd: 15`.
Verify current rates before Phase 5 — they change often.

## Known trade-offs of native video-model audio
- **Voice drift:** each clip is generated independently, so a character's voice can vary
  shot to shot. Mitigation: identical voice description in every prompt; pick the best of
  2 variants for dialogue-heavy shots; switch that story to `hybrid`/`elevenlabs` if drift
  is noticeable.
- **Exact wording:** occasionally a word is dropped or changed. Gate 3 review catches it;
  `reel reject --notes "shot 2: line wrong"` regenerates that clip only.
- **Narration across cuts** isn't possible per clip — use `hybrid` for long narrator VO.

## Out of scope (v1)
Auto-posting to Instagram; separate lip-sync step (native audio already syncs mouths
to its own dialogue); music generation; multi-language versions.

## Stretch
Streamlit review UI (thumbnails + approve/reject buttons); LTX as alternate video provider;
auto-generated cover image and caption/hashtags; Hindi/Bengali VO versions.
