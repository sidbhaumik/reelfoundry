# CLAUDE.md — Story-to-Reel Agent Pipeline

## What this project is
A multi-agent pipeline that turns a rough story brief into a finished Instagram reel
(9:16, 1080×1920). A story moves through stage folders under `studio/`, one agent per stage,
with human approval gates. Full spec: `docs/SPEC.md`. Build order: `docs/BUILD_PLAN.md`.

```
studio/00_draft_storyboard/<story>/brief.md          ← user writes (template: templates/brief_template.md)
  Agent 1 Story Director (Claude)    → studio/01_polished_storyboard/<story>/storyboard.md + shots.json
  ✋ GATE 1: user approves storyboard
  Agent 2 Art Director (Gemini image)→ studio/02_shots/<story>/characters/*.png  (or reuse studio/characters/)
  ✋ GATE 2: user approves character sheets
                                     → studio/02_shots/<story>/shot_XX.png
  Agent 3 Animator (Gemini Omni Flash, image+refs→video, native audio: dialogue/VO + SFX)
                                     → studio/02_shots/<story>/clips/shot_XX.mp4
  Agent 4 Editor (Claude EDL → FFmpeg; music, captions, loudness; ElevenLabs optional)
                                     → studio/03_review/<story>/reel_vN.mp4
  ✋ GATE 3: approve → studio/04_final_cut/<story>/ (+ post.md, cover.jpg)
             reject + notes → redo affected shots only
```

## Stack
- Python 3.11+, `uv` (`uv sync`, `uv run ...`)
- Claude Agent SDK (`claude-agent-sdk`) for Agents 1 and 4
- `google-genai` SDK for Gemini image (latest Nano Banana) and video (Gemini Omni Flash;
  no alternate yet: Veo 3.1 on the Gemini API was shut down 2026-10-22). **All model IDs live in `config/pipeline.yaml`** — never hardcode them
- Audio: **native video-model audio by default** (dialogue, narration, SFX generated with each clip).
  `elevenlabs` is an optional extra (`uv sync --extra elevenlabs`), used only when
  `audio.mode` is `elevenlabs` or `hybrid` in `config/pipeline.yaml`
- FFmpeg (system binary) for all rendering — called via `subprocess`, never re-implemented
- `pydantic` models, `pyyaml` config, `typer` CLI, `watchdog` for folder watching,
  `streamlit` (optional `ui` extra) for the web app
- `pytest`, `ruff`

## Layout
- `src/reelfoundry/models.py` — Stage, Brief, Shot, SpokenLine, Storyboard, StoryState (pydantic)
- `src/reelfoundry/brief.py` — parses brief.md · `planning.py` — shot durations + storyboard rules
- `src/reelfoundry/studio.py` — folder layout + state persistence (`studio/_state/<story>.json`)
- `src/reelfoundry/setup.py` — readiness checks (`reel check`, the web app's Setup panel); keys
  are checked for being set, never shown · `music.py` — licensed track uploads to `assets/music/`
- `src/reelfoundry/library.py` — the character library outside a story: redraw a sheet (to
  `sheet_new.png`), keep / discard / undo (`sheet_prev.png`); redraw costs go to
  `_state/_library.json` · `archive.py` — move a story to `_archive/<story>/` and back
- `src/reelfoundry/budget.py` — budget guard (call before every paid request) · `costs.py` — cost
  forecast at gates 1–2 and gate-3 redo estimates, from the prices in config
- `src/reelfoundry/agents/base.py` — agent protocols (StoryDirector, CharacterArtist, ShotArtist,
  Animator, Editor); agents call `ctx.say("…")` before each paid item for live progress · `agents/fake.py` — dry-run agents. Real agents go in new modules
  (`story_director.py`, `art_director.py`, `animator.py`, `editor.py`, `reviewer.py` for
  gate-3 notes, `social.py` for the Instagram post at the final cut) and are wired in `cli.real_agents()`
- `src/reelfoundry/providers/` — thin clients: `gemini_image.py`, `video.py` (Omni behind a `VideoProvider` interface + a Gemini transcriber for picking dialogue takes), `ffmpeg.py`,
  `elevenlabs_tts.py` (optional; import lazily so the app runs without the package installed)
- `src/reelfoundry/orchestrator.py` — reads/writes `state.json`, decides the next stage, enforces gates
- `src/reelfoundry/cli.py` — `reel run`, `check`, `characters`, `redraw`, `keep`, `discard`,
  `undo-sheet`, `archive`, `restore`, `status`, `approve`, `reject`, `reopen`, `post`, `clip`, `watch`, `app`
- `src/reelfoundry/app.py` — agent wiring shared by the CLI, watcher and web app
- `src/reelfoundry/watch.py` — brief watcher · `review.py` + `review_app.py` — the web app (Streamlit)
  (`uv run --extra ui reel app`; `reel review` is an old alias), including the new-story brief form and reference-photo uploads
- `config/pipeline.yaml` — models, budgets, reel defaults
- `studio/` — the stage folders (user-visible). `studio/characters/` = reusable character library.

## Non-negotiable rules
1. **One `state.json` per story** (in its current stage folder) is the source of truth:
   stage, approvals, per-shot status, retries, cost log. Every agent reads and updates it.
2. **Never pass a gate without an explicit approval** recorded by `reel approve`. No agent
   may approve on the user's behalf.
3. **Budget guard.** Before any paid call, estimate cost; refuse if the story would exceed
   `budget_usd` in config. Log actual cost per call in `state.json`.
4. **Cache by content hash.** Same prompt + refs + params → reuse the existing file. Never pay twice.
5. **Character consistency:** every shot image call AND every video call includes the approved
   character sheet(s) and `style_guide.md` as references (video calls: keyframe + sheets, at most `video.max_images` images).
6. **LLM decides, code renders.** The Editor writes an Edit Decision List (JSON); FFmpeg
   renders it deterministically. No LLM-generated shell commands.
7. **Secrets only in `.env`** (GEMINI_API_KEY, ANTHROPIC_API_KEY; ELEVENLABS_API_KEY only if
   that mode is used). Never print or commit them.
8. **Tests never call paid APIs.** Providers are mocked; a `--dry-run` mode uses placeholder images/clips.
9. **Music only from `assets/music/`** (user-supplied, licensed). Never download music, and
   always tell the video model "no music" — per-clip music clashes at every cut.
10. **Audio lives in the storyboard.** Every spoken line is written verbatim in `shots.json`
   with speaker, delivery and the character's voice description; video prompts are built
   from those fields only, so audio is reproducible and reviewable at Gate 1.

## Public repo hygiene
- This repo is public-ready. `studio/` holds ONLY the fictional sample (Brutus & Pickles).
- The owner's real characters, briefs and media live in `my_studio/` (git-ignored, selected
  via `REEL_STUDIO` in `.env`). Never copy anything from `my_studio/` into `studio/`, tests,
  docs or commit messages, and never quote it in code comments.
- Tests use only the sample studio and inline fixtures.

## Commands
- `uv run pytest -q`
- `uv run ruff check . --fix && uv run ruff format .`
- `uv run reel run bulldog-vs-cat --dry-run`
- `uv run reel check` — FFmpeg, API keys (set or not), music, budget
- `uv run reel characters` · `uv run reel redraw <name> --notes "..."` then `reel keep <name>`
- `uv run reel archive <story>` · `uv run reel restore <story>`
- `uv run reel status` · `uv run reel approve <story>` · `uv run reel reject <story> --notes "..."`
- `uv run reel reopen <story>` — send a FINAL story back to gate 3 (approval cleared)
- `uv run reel post <story> --notes "..."` — rewrite a FINAL story's Instagram post (manual posting only)
- `uv run reel watch` · `uv run --extra ui reel app` (plain `uv run` drops the ui extra)

## Working style
- Before coding a phase, propose a plan in 3–6 bullets and wait for approval.
- Build each provider behind an interface with a fake implementation first.
- After each phase: tests + lint pass, update the Status table in `docs/BUILD_PLAN.md`.
- Look up current SDK docs (google-genai, Gemini Omni, Veo, ElevenLabs, Claude Agent SDK) before coding
  against them — model names and parameters change often.
