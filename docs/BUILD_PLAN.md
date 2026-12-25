# Build Plan — one phase per Claude Code session

Start `claude` in this folder and run `/next-phase` (or paste the prompt). Approve the plan
before code is written. Commit after each phase.

### Phase 0 — Setup (≈20 min)
> Read CLAUDE.md and docs/SPEC.md. Set up the uv project from pyproject.toml, create the
> package layout, ruff + pytest config, a smoke test, and git init. Check that ffmpeg is
> installed and tell me how to install it if not. Plan first.

### Phase 1 — Models, state and orchestrator skeleton (≈1 hr)
> Implement the pydantic models from SPEC.md, state.json read/write, and an orchestrator
> that moves a story folder through stages using FAKE agents (placeholder files). Add the
> CLI: `reel run`, `reel status`, `reel approve`, `reel reject`. Test that gates block
> progress until approved and that a story folder moves between stage folders correctly.

**Why first:** you get the whole pipeline running end-to-end for $0 before any AI is added.

### Phase 2 — Agent 1: Story Director (≈1–1.5 hrs)
> Build the real Story Director in `src/reelfoundry/agents/story_director.py`, implementing the
> `StoryDirector` protocol in `agents/base.py` (same contract as `FakeStoryDirector`).
> Look up the current Claude Agent SDK docs first. Requirements:
> - Reuse `parse_brief()`; if it reports problems, write questions.md and return False —
>   no LLM call. Also ask the model to flag ambiguities and write them to questions.md.
> - Inputs to the model: the brief, each character's `description.md` (Look + Voice) and
>   `studio/characters/style_guide.md`, min/max shot length (the model picks the shot count and
>   durations; `plan_durations()` is only a fallback hint), and
>   `feedback.md` from the storyboard folder if a previous version was rejected at Gate 1.
> - Output: structured JSON validated against `Storyboard` (pydantic). Voice text in each
>   SpokenLine is copied verbatim from the character's Voice section. Every shot lists SFX +
>   ambience and its motion_prompt ends with "no background music".
> - Run `check_storyboard()` on the result; if it fails, send the errors back to the model
>   for one repair attempt, then fail loudly.
> - Write shots.json and a readable storyboard.md (logline, beat sheet, shot table with
>   script column) — reuse the fake's markdown layout.
> - Record token cost in state via `state.add_cost()` and call `check_budget()` first.
> - Wiring: add `--agents real|fake` per stage, or simplest: in `cli.real_agents()` use the
>   real StoryDirector and fake agents for the rest, clearly labelled, until later phases land.
> - Tests: mock the model call (no network in tests); cover valid output, repair loop,
>   feedback.md being included, and the incomplete-brief path.
> Then run it for real on the sample story `bulldog-vs-cat` and show me storyboard.md.

**Useful immediately:** even before images work, this gives you storyboards for your reels.

### Phase 3 — Agent 2a: Character sheets + style guide (≈1 hr)
> Implement the Gemini image provider (look up the current google-genai docs and the
> newest Nano Banana model ID first; put it in config, never in code). Generate a character sheet per character unless one exists in
> studio/characters/. Add content-hash caching and the budget guard. Then GATE 2.

### Phase 4 — Agent 2b: Shot keyframes (≈1 hr)
> Generate one 9:16 keyframe per shot, passing approved sheets + style_guide.md as
> references. Generate N variants and pick the best with a Claude vision check; keep the
> rest in variants/. Log cost per call.

### Phase 5 — Agent 3: Animator (≈1 hr)
> Implement a video provider interface with Gemini Omni Flash as default and Veo as
> alternate (look up current docs: model ID, 9:16, 3–15s durations, reference images,
> extending from a previous interaction, audio, polling). Pass the keyframe + character
> sheets as references; chain same-scene shots for continuity. Build the video prompt
> from the shot's visual + audio fields (dialogue in quotes, voice, delivery, SFX, "no
> music"). Respect `audio.mode`. Retry ≤ 2 with softened prompt, then Ken Burns fallback
> via FFmpeg. Run on ONE dialogue shot first to check cost, voice and lip-sync.

### Phase 6 — Agent 4: Editor (≈1.5–2 hrs)
> Claude writes edl.json; an FFmpeg renderer turns the EDL into reel_vN.mp4 (1080×1920,
> 30fps): keep the clips' native audio, loudness-normalise, duck music under speech, burn in captions
> from the storyboard lines, and output a contact sheet. Snapshot-test the FFmpeg command
> builder (no rendering in unit tests). Add the optional ElevenLabs path (`elevenlabs` and
> `hybrid` modes) behind a lazy import, only after the native-audio path works.

### Phase 7 — Review loop (≈1 hr)
> `reel reject --notes` → Claude maps notes to shots/stages → orchestrator re-runs only those
> and renders reel_v(N+1). `reel approve` moves to 04_final_cut and writes a summary
> (total cost, versions, time taken).

### Phase 8 — Nice to have
> Folder watcher (watchdog) so dropping a brief starts the run; Streamlit review page;
> LTX as alternate video provider.

---

## Status
| Phase | Status | Notes |
|---|---|---|
| 0 | done | uv project, ruff, pytest |
| 1 | done | Orchestrator, state, CLI, fake agents; 20 tests; dry run renders a placeholder reel with ffmpeg |
| 2 | done | Real Story Director (Claude Agent SDK, structured JSON); code enforces voices, no-music, SFX; 1 repair; real mode stops after gate 1 until Phase 3. Follow-up: model picks shot count + durations (plan_durations = fallback hint); check_storyboard enforces one camera setup per shot, 3–5s shots for comedy/quick cuts, shot_01 hook in first 2s; 47 tests |
| 3 | done | Art Director: Gemini Nano Banana 3 via Interactions API (`providers/gemini_image.py`, model from config); sheet per new character from description.md Look + style guide, optional `refs/` photos, previous sheet + feedback.md on gate-2 redo; content-hash cache in `studio/_cache/images`; budget guard + per-call cost log; 60 tests |
| 4 | done | KeyframeArtist: 9:16 keyframe per shot from `image_prompt` + setting/action/camera, approved sheets as refs (≤ `max_character_refs`), previous shot's keyframe for continuity, previous take + gate-3 notes on redo; `variants_per_shot` versions (all kept in `variants/`); Claude (Agent SDK, images in a streamed message) scores them and picks one → `keyframes.md`; falls back to v1 if the pick fails; images and verdicts cached; budget guard per shot. Gemini client never retries 429 (fails fast with a billing hint); connector warning from the SDK hidden. Real run on the sample: 6 keyframes, $0.69; 74 tests |
| 5 | done | Animator: Gemini Omni 1.2 Flash via Interactions API (`providers/video.py`); keyframe = first frame, sheets + style guide as refs, 9:16, shot duration, 720p; prompt only from storyboard fields per `audio.mode` (lines in quotes with voice + delivery, SFX, ambience, "no music"); dialogue shots get 2 takes, a Gemini Flash-Lite transcript picks the best script match (ties → less softened take); capitalised emphasis is lowercased in the prompt with a stress note (\"MY\" was spoken as letters); blocked → same prompt once more → 2 softened retries → Ken Burns fallback (`providers/ffmpeg.py`), shot marked FAILED; 429 stops (no fallback); clips + transcripts cached; interaction IDs in state; `reel clip <story> <shot>` makes one clip without moving the story; real test on shot_02: first frame + sheets accepted; after the fixes both takes said the line exactly ($0.56 a run). Veo 3.1 was shut down on the Gemini API (2026-10-22), so there is no alternate provider; Omni's extend continues one clip, so it isn't used to chain shots. 98 tests |
| 6 | done | Editor: Claude (Agent SDK, structured output) writes an EdlDraft from the storyboard, measured clip lengths, Ken Burns status and the music library; `edit.py` checks it (storyboard order, trims never cut into a speech window, crossfades ≤ 0.3s, captions verbatim and inside the kept part, every line captioned, ≤ 90s, music file exists); one repair round, then a plain default edit. `providers/ffmpeg.py` renders it in one command: trim + scale to 1080×1920@30, cuts/xfade, per-clip loudnorm, optional music bed ducked under the storyboard's speech windows, caption PNGs drawn with Pillow (this FFmpeg build has no libass/drawtext) overlaid in time, final -14 LUFS. Outputs reel_vN.mp4, edl_vN.json, contact sheet, review_vN.md. ElevenLabs modes not built (stop with a clear error). Real run on the sample: Claude edit valid first try ($0.015), reel_v1 22.3s at -13.9 LUFS, whole story $3.73. 116 tests |
| 7 | done | Reviewer (`agents/reviewer.py`): Claude (Agent SDK, structured output) reads the gate-3 notes, storyboard, clip transcripts and last edit list and returns the smallest redo per shot: edit (re-edit only), clip (new video from the same keyframe), keyframe (new picture + clip) or storyboard (back to gate 1 with `feedback.md`; unchanged shots reuse cached pictures and clips). Code checks the plan (known shots, one entry each, edit-level shots folded into the editor note); plans cached by content hash; falls back to "shot N" matching if the call fails. The shot's note goes into the video prompt, so a clip redo misses the cache and really makes a new clip. `reel reject` at gate 3 shows the plan + estimated cost and asks before spending (`--yes` skips); plan saved as `revision_vN.md` and in `state.revisions`. `reel approve` copies reel, edit list and storyboard to `04_final_cut/` with `summary.md`: versions with notes and cost each, cost by agent, time from first run to approval. `reel reopen` sends a FINAL story back to gate 3 (approval cleared, reels and costs kept). 131 tests |
| 8 | done | `reel watch` (watchdog): saving `00_draft_storyboard/<story>/brief.md` runs that story once the file is quiet for 3s; only unstarted stories (or NEEDS_INPUT) run, so it never restarts a story or passes a gate; one at a time; `--dry-run`. `reel review` (optional `ui` extra, Streamlit, localhost, headless): story list, what each gate waits on (storyboard, sheets, reel player + contact sheet + transcripts, final summary), Run / Approve / Reject / Reopen buttons calling the same orchestrator methods as the CLI; at gate 3 Reject shows the plan + cost and redoes only on Confirm. Page data in `review.py` (plain functions), shared agent wiring in `app.py`. Dry-run redo estimates show $0. README rewritten as a showcase with the sample contact sheet. LTX as a second video provider deferred (needs a docs check, a second paid account, and audio that fits rule 10; `VideoProvider` keeps it one module away). 141 tests |
| 9 | done | Easier start, clear costs, ready to post. `costs.py`: per-shot keyframe and clip prices from config, shared by the gate-3 redo estimate and a new forecast at gates 1 and 2 (new sheets, keyframes, clips with dialogue takes, edit; upper bound, $0 in dry runs, warns when over the budget left); shown after `reel run`/`status`, and `reel approve` at gates 1–2 shows it and asks first (`--yes` skips); on the review page beside Approve. Sample: forecast $3.35, actual $3.05 without test clips. Review page "New story" form and "Edit the brief" (unstarted or NEEDS_INPUT): `brief.write_brief` writes the template format (round-trips through `parse_brief`), new characters get `characters/<name>/description.md` (the Art Director needs it at gate 2), never overwriting one; separate widget keys so the new form never inherits an edit. `agents/social.py`: on gate-3 approval Claude writes `post.md` (caption with hook, hashtags, alt text) and picks the cover shot; code enforces Instagram's 2,200 characters and 5 hashtags (cap since Dec 2025, `social.max_hashtags`), FFmpeg grabs `cover.jpg` (1080×1920) from the middle of that shot via the edit list; cached, budget-checked, cost logged; template caption in dry runs or on any failure, and an approval never fails over it. `reel post <story> --notes` rewrites it; the final view shows the caption with a copy button, the cover and downloads. Brief template no longer says Veo. 182 tests |
| 10 | done | Reference photos from the brief form: an optional section with one upload box per character row (PNG, JPG, WebP; at most `images.max_character_refs` per character, 10 MB each, and `reel review` caps Streamlit uploads at 10 MB to match). `review.save_brief` checks photos with the rest of the form and writes nothing if anything is wrong. Each photo is re-saved as a fresh PNG (upright, ≤ 2048 px, no EXIF/GPS/camera details) to `characters/<slug>/refs/ref_NN.png`, never overwriting; characters with an approved sheet are refused, since their sheet is reused. The edit form shows saved photos as thumbnails, and gate 2 shows each new sheet beside the photos it was drawn from. The page is now called the web app: `reel app` starts it (`reel review` stays as a hidden alias), the tab is titled ReelFoundry, and the sample's Run starts with Dry run ticked so a first click is free. README Quick start offers two routes (web app, terminal). 198 tests |
| 11 | done | Fewer surprises on a first real run. **Setup check** (`setup.py`): API keys set or not (values never read into output), the ElevenLabs key only when `audio.mode` needs it, FFmpeg and FFprobe, music track count, budget; shown by `reel check` and a Setup panel in the web app's sidebar. A missing key greys out real runs, approvals and redos with the reason; dry runs need only FFmpeg; a missing `ANTHROPIC_API_KEY` is a warning, since a signed-in Claude Code also works. **Live progress:** `StepContext.say` (silent by default) gives agents a line before each paid item ("Keyframe 3 of 6 (shot_03), version 2", "Clip 2 of 6 (shot_02), take 1 of 2", "(cached, free)", "Claude writes the edit list", "Rendering with FFmpeg"); the orchestrator adds stage lines and the money spent so far, and never lets a display error stop a run. `reel run/approve/reject` print them; the web app shows them in a status box. **Music from the web app** (`music.py`): an upload box in the Setup panel and at gate 3 (MP3, WAV, M4A, AAC, FLAC, OGG; 25 MB; its own `max_upload_size`, so photo boxes keep 10 MB). Saving needs the "I own this track or have a licence" box; FFprobe must find at least 5 s of real audio; names are made safe and never overwrite. At gate 3 it fills the notes with an edit-only redo for that track, which the user plans and confirms as usual. 216 tests |
| 12 | done | Change a character after approval, and clear away stories. **Character library** (`library.py`): `reel characters` and a Characters view in the web app show each sheet, photos, Look text and the stories that use it. A redraw (notes required) draws one new sheet from the current sheet, the Look, the style guide and the reference photos, with the budget guard first, the content-hash cache, and its cost logged to `_state/_library.json` (a StoryState, hidden from story lists); a dry run makes a free, uncached placeholder. It is saved as `sheet_new.png` beside the old one, and nothing changes until the user keeps it (`reel keep`, or **Keep new**); the old sheet becomes `sheet_prev.png` and `reel undo-sheet` swaps them back. The page also edits the Look and adds photos to approved characters (the brief form now points there instead of refusing outright). A note says which stories already have pictures and need a gate-3 redo for the new look. **Archive** (`archive.py`): `reel archive` / `reel restore` and an Archive section (with a confirm box) on every story's page move its stage folders and state to `_archive/<story>/` and back, layout intact; refused if the name is in use again; the library, caches and music are never touched; `reel status` counts archived stories. 235 tests |
| 13 | done | First-run polish, from following the README on a fresh clone. **Plain stage names** in the web app (`review.STAGE_NAMES`): the banner after an action ("storyboard ready for your approval (gate 1)"), a short Stage box ("Gate 1", "Working", "Final") that no longer gets cut off, the sidebar ("waiting at gate 1") and the stopped heading; the CLI and `state.json` keep the Stage codes, and an action keeps its story selected after the label changes. **Required fields** in the brief form are marked with *, with a note at the top. **Gate 1 storyboard** shows one block per shot (`render.with_shot_blocks`, from `shots.json`: shot, length, characters, action, camera, lines, sound) instead of the wide table; `storyboard.md` is unchanged, and a broken `shots.json` falls back to it. **Dry-run costs:** gate 3 and the final post's Rewrite say "free in a dry run". **README** Quick start has the one-time setup (uv and FFmpeg installs) and Real runs says where to get each key, that Gemini's image and video models are paid tier only (Set up billing in AI Studio, checked on Google's pricing page 2026-12), what a reel costs, and `cp .env.example .env`. 244 tests |
