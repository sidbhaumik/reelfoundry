<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/header-dark.svg">
  <img src="docs/images/header-light.svg" alt="ReelFoundry: idea, storyboard, characters, shots, edit, final cut, with your approval after the storyboard, characters and edit" width="100%">
</picture>

**A multi-agent pipeline that turns a rough story brief into a finished, voiced, captioned
9:16 Instagram reel, with a human approving every step that matters.**

[![CI](https://github.com/sidbhaumik/reelfoundry/actions/workflows/ci.yml/badge.svg)](https://github.com/sidbhaumik/reelfoundry/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![Claude Agent SDK](https://img.shields.io/badge/Claude-Agent%20SDK-D97757)
![Gemini](https://img.shields.io/badge/Gemini-image%20%2B%20Omni%20video-4285F4?logo=googlegemini&logoColor=white)
![FFmpeg](https://img.shields.io/badge/FFmpeg-render-007808?logo=ffmpeg&logoColor=white)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[How it works](#how-it-works) · [Quick start](#quick-start) · [Web app](#web-app) ·
[Cost](#what-a-reel-costs) · [Design](#design-decisions) · [Project layout](#project-layout)

<a href="https://github.com/sidbhaumik/reelfoundry/releases/download/v0.5.0/bulldog-vs-cat-sample-reel.mp4"><img src="docs/images/demo.webp" alt="The sample reel playing: Brutus the bulldog guards the counter, Pickles the cat steals the treat" width="300"></a>

<sub>The sample reel <code>bulldog-vs-cat</code>: six shots, 16.6 seconds, written, drawn,
animated, voiced and edited end to end for $3.78.<br>
Preview is silent. <a href="https://github.com/sidbhaumik/reelfoundry/releases/download/v0.5.0/bulldog-vs-cat-sample-reel.mp4"><b>▶ Download the MP4 with sound</b></a> (10 MB).</sub>

</div>

## How it works

```mermaid
flowchart TB
    subgraph prep["1 · Plan and design"]
        direction LR
        brief(["📝 brief.md"]) --> SD["<b>Story Director</b><br/>Claude"] --> G1{{"✋ Gate 1<br/>storyboard"}} --> AD["<b>Art Director</b><br/>Gemini image"] --> G2{{"✋ Gate 2<br/>characters"}}
    end
    subgraph produce["2 · Produce"]
        direction LR
        KA["<b>Keyframe Artist</b><br/>Gemini image + Claude judge"] --> AN["<b>Animator</b><br/>Gemini Omni Flash"] --> ED["<b>Editor</b><br/>Claude edit list → FFmpeg"]
    end
    subgraph review["3 · Review"]
        direction LR
        G3{{"✋ Gate 3<br/>reel_vN"}} -->|approve| SW["<b>Social writer</b><br/>Claude: caption, cover"] --> FINAL(["🎬 final cut<br/>+ post"])
        G3 -->|reject + notes| RV["<b>Reviewer</b><br/>Claude: smallest redo"]
    end

    prep --> produce --> review
    review -. "redo edit · clip · keyframe" .-> produce

    classDef agent fill:#eef2ff,stroke:#6366f1,stroke-width:1.5px,color:#1e1b4b
    classDef gate fill:#fff7ed,stroke:#f97316,stroke-width:1.5px,color:#7c2d12
    classDef io fill:#ecfdf5,stroke:#10b981,stroke-width:1.5px,color:#064e3b
    classDef stage fill:transparent,stroke:#94a3b8,stroke-width:1px,stroke-dasharray:4 3
    class SD,AD,KA,AN,ED,RV,SW agent
    class G1,G2,G3 gate
    class brief,FINAL io
    class prep,produce,review stage
```

Purple boxes are agents, orange hexagons are your approval gates. Claude plans, judges,
edits and writes the post; Gemini draws and animates; FFmpeg renders. A rejected reel goes back only as far as
the notes need: a new edit, clip or keyframe, or (for a story change) back to gate 1.

| Agent | Model | Makes |
|---|---|---|
| Story Director | Claude | Storyboard: shots, camera, every spoken line with voice and delivery |
| Art Director | Gemini image | Character turnaround sheets, reused across stories |
| Keyframe Artist | Gemini image + Claude as judge | Two versions of each shot's first frame; Claude picks one |
| Animator | Gemini Omni Flash | A clip per shot with lip-synced dialogue and sound effects; best of two takes by transcript |
| Editor | Claude, rendered by FFmpeg | Edit decision list: trims, cuts, captions, music bed, loudness |
| Reviewer | Claude | Your gate-3 notes mapped to the smallest redo per shot |
| Social writer | Claude, cover by FFmpeg | The Instagram caption, hashtags, alt text and cover frame |

Every shot of the sample reel, with its start time and length in the edit:

<img src="docs/images/sample_contact_sheet.jpg" alt="Contact sheet of the sample reel's six shots" width="100%">

## Quick start

A dry run uses placeholder agents, so it needs no API keys and costs nothing. Setup is a
few terminal commands, once; after that the web app does the rest.

**1. Install the tools** (once per machine): [uv](https://docs.astral.sh/uv/), which also
fetches Python 3.11+ if you don't have it, and FFmpeg.

```bash
brew install uv ffmpeg                                     # macOS (Homebrew)
```

```bash
sudo apt install ffmpeg && curl -LsSf https://astral.sh/uv/install.sh | sh    # Ubuntu / Debian
```

It's built on macOS and tested on Linux; Windows isn't tested yet.

**2. Get ReelFoundry:**

```bash
git clone https://github.com/sidbhaumik/reelfoundry.git && cd reelfoundry
uv sync
```

Run `uv run reel check` to see what's ready: FFmpeg, your API keys (only whether they
are set), music tracks and the budget. Then pick how you want to work. Both routes use
the same stories, gates and costs, so you can switch at any time.

### Option A: the web app (no terminal after this)

```bash
uv run --extra ui reel app        # opens http://localhost:8501
```

- **Try the sample:** pick `bulldog-vs-cat`, leave **Dry run** ticked and press **Run**.
  Press **Approve** at each gate to get a slideshow reel with placeholder pictures.
- **Make your own:** press **New story** and fill in the form: characters (a name is
  enough for ones already in your library), length, and a rough story idea. You can add
  up to 4 reference photos of a new character for the Art Director to draw from. Press
  **Save and run**.

<img src="docs/images/new_story_form.jpg" alt="The New story form: story name and title, a character table with a new corgi called Biscuit and Pickles from the library, and two reference photos uploaded for Biscuit" width="720">

Keep `--extra ui` in the command: a plain `uv run` removes the web app's packages again.

### Option B: the terminal

```bash
uv run reel run bulldog-vs-cat --dry-run    # stops at gate 1
uv run reel approve bulldog-vs-cat          # gate 1 → gate 2 → … → a slideshow reel
uv run reel status

uv run reel new my-story    # then fill in studio/00_draft_storyboard/my-story/brief.md
uv run reel run my-story    # writes the storyboard and waits at gate 1
```

For reference photos, put them in `studio/characters/<name>/refs/`. `reel watch` starts
a story as soon as you save its `brief.md`.

### Real runs

Real runs are paid: a reel like the sample costs about $4, mostly the video clips, and
each story stops at its budget ($15 by default). You need two API keys:

- **Gemini** (pictures and clips): create a key in [Google AI Studio](https://aistudio.google.com/apikey),
  then press **Set up billing** next to its project. The image and video models have no
  free tier, so a key without billing is refused. Google asks for a prepayment, usually
  at least $5.
- **Claude** (storyboard, judging, editing, the post): create a key in the
  [Claude Console](https://platform.claude.com/settings/keys) under Settings → API keys.
  If Claude Code is signed in on this machine, the Claude steps can use that instead.

Copy the example file and paste the keys into it (it stays on your machine and is never
committed):

```bash
cp .env.example .env
```

Check them with `reel check` or the web app's **Setup** panel, which only shows whether
each key is set, then untick **Dry run** in the app or leave out `--dry-run`. While it runs you see each step as it happens, such as `Clip 3 of 6
(shot_03), take 2 · $1.41 spent`, in the terminal or the app.

**Music is optional.** Every clip already comes with sound from Gemini: the characters'
voices, sound effects and the ambience of each scene, all written in the storyboard. For
a music track under the whole reel, such as a particular song or style, put tracks you
own or have a licence for in `assets/music/`, or add them in the web app; the Editor
picks one. ReelFoundry never makes or downloads music itself.

Models, prices and the per-story budget live in `config/pipeline.yaml`. Before you approve gates 1 and 2 you see what the next
step will cost, and nothing is spent on a gate-3 redo until you confirm its plan.

<details>
<summary><b>All commands</b></summary>

| Command | Does |
|---|---|
| `reel new <story>` | Create a brief from the template |
| `reel run <story>` | Advance a story to the next gate |
| `reel approve <story>` | Approve the gate it waits at, then continue; at gates 1 and 2 shows what that will cost first |
| `reel reject <story> --notes "…"` | Redo with notes; at gate 3 shows the redo plan and its cost first |
| `reel reopen <story>` | Send a final story back to gate 3 |
| `reel post <story> --notes "…"` | Rewrite a final story's Instagram caption and cover |
| `reel clip <story> <shot>` | Make one clip now, to check voice and cost |
| `reel watch` | Saving a brief.md starts its story (it stops at gate 1) |
| `reel check` | Is this machine ready? FFmpeg, API keys (set or not), music, budget |
| `reel characters` | The character library: sheets, photos, and which stories use each |
| `reel redraw <name> --notes "…"` | Redraw a character's sheet (shows the cost first); `reel keep`, `reel discard` or `reel undo-sheet` after |
| `reel archive <story>` | Move a story out of the list, keeping every file; `reel restore <story>` brings it back |
| `reel app` | Open the web app (`uv run --extra ui reel app`); `reel review` still works |
| `reel status` | Where every story is, and what it has cost |

</details>

## Web app

`uv run --extra ui reel app` opens a local page that covers a story from brief to post,
with the same gates and costs as the commands. Approving is always your own click.

- **Setup:** a sidebar panel that checks FFmpeg, your API keys (never shown), any music
  tracks and the budget. Without a key, real runs are greyed out with the reason; dry runs still work.
- **While it works:** a status box lists each step as it happens, with what is spent so
  far.
- **New story:** the brief as a form, with reference photos for new characters. Photos
  are cleaned of location and camera details before they're saved or sent.
- **Gates 1 and 2:** the storyboard, or each new character sheet beside the photos it
  was drawn from, and what approving will cost.
- **Gate 3:** the reel with its contact sheet, edit notes and clip transcripts. Reject
  first shows Claude's redo plan and its cost; nothing is spent until you confirm. Optional
  **Add music** puts a track you own or have a licence for under the reel, as an
  edit-only redo.
- **Characters:** every library character's sheet, photos and look, and the stories that
  use them. **Redraw** makes a new sheet from your notes (about $0.05, or free as a dry
  run) and shows it beside the old one; nothing changes until you press **Keep new**,
  and the earlier sheet can be put back.
- **Archive:** each story can be archived from the bottom of its page. Its files move to
  `_archive/` and **Restore** in the sidebar brings it back.
- **Final cut:** the Instagram caption ready to copy, the cover, downloads, and a box to
  rewrite the post.

<img src="docs/images/review_demo.webp" alt="Walkthrough of the web app at gate 3: reel v2 of the sample plays, then the review notes and cut list, the revision note that produced v2, the clip transcripts, and a reviewer typing what should change" width="100%">

<sub>Gate 3 on the sample reel: watch the cut, read the edit notes and what each dialogue take actually said, then approve or write what should change.</sub>

## What a reel costs

The sample reel, from the cost log in its `state.json`:

| Agent | Calls | Cost |
|---|---|---|
| Story Director | storyboard | $0.12 |
| Art Director | 2 character sheets + 12 keyframe versions | $0.71 |
| Keyframe judge | 6 picks | $0.08 |
| Animator | clips, 2 takes for dialogue shots, transcripts | $2.81 |
| Editor | 2 edit lists: the first cut, then a tighter one | $0.037 |
| Reviewer | 1 redo plan: "trim shots 3 and 4, about 16-17s" | $0.017 |
| Social writer | Instagram caption, hashtags, alt text, cover pick | $0.011 |
| **Total** | | **$3.78** |

The first cut ran 22 seconds. One note at gate 3 ("trim shots 3 and 4, about 16-17s")
became an edit-only redo: a 16.6-second cut for $0.04, with no new pictures or clips.
Of the 10 clips generated, 6 are in the reel. The other 4 cost $1.12: $0.56 of test clips made
while tuning a dialogue prompt, and $0.56 of second takes for the two dialogue shots.
Every call is checked against the budget before it's made, and nothing is paid for twice.
Before you approve gates 1 and 2 you see the forecast for the rest of the run: for the
sample it was $3.35 at most, against $3.05 actually spent once the test clips are left out.
The Instagram caption adds about $0.02 at the final cut.

## Design decisions

- **LLM decides, code renders.** Claude writes a JSON edit decision list; code checks it
  (shot order, trims never cut into a spoken line, captions word for word) and builds the
  FFmpeg command. No model-written shell commands.
- **Humans approve, agents never do.** Each gate needs `reel approve` or a click in the
  web app. One `state.json` per story records stage, approvals, per-shot status and
  every cent spent.
- **Never pay twice.** Every paid call is cached by a hash of its model, prompt, reference
  images and settings, and checked against a per-story budget first.
- **Audio lives in the storyboard.** Every spoken line, its speaker, delivery and voice are
  written in `shots.json` and reviewed at gate 1. Video prompts are built only from those
  fields. Dialogue shots get two takes, and a transcript picks the one that says the line
  exactly.
- **Cheap redos.** "Shot 6: the cat should sound smug" redoes one clip, not a keyframe and
  six clips, and you see the plan and its cost before anything is spent.
- **Fail soft, never silently.** A blocked clip is retried, then softened, then replaced by
  a Ken Burns pan of its keyframe and flagged for review. A billing error stops the run.

## Project layout

```
src/reelfoundry/
├── agents/          Story Director, Art Director, Keyframe Artist + judge,
│                    Animator, Editor, Reviewer, Social writer, and fake agents
│                    for dry runs
├── providers/       Gemini image and video, FFmpeg, captions, content-hash cache
├── orchestrator.py  stages, gates and redo routing
├── costs.py         cost forecast and redo estimates, from the prices in config
├── setup.py         readiness checks for `reel check` and the web app
├── library.py       the character library: redraw, keep, discard, undo
├── archive.py       archive and restore stories
├── music.py         adding licensed tracks to the music library
├── edit.py          edit decision list checks
├── cli.py           the `reel` command
├── watch.py         brief watcher
└── review_app.py    the web app (Streamlit)
config/pipeline.yaml models, prices, budget, reel settings
studio/              the stage folders, with the fictional sample story
```

A story moves through `studio/00_draft_storyboard` → `01_polished_storyboard` →
`02_shots` → `03_review` → `04_final_cut`. Your own characters and reels can live in a
git-ignored `my_studio/`: set `REEL_STUDIO=my_studio` in `.env`.

## Development

```bash
uv run pytest -q                                   # 244 tests, no paid API calls
uv run ruff check . --fix && uv run ruff format .
```

Every provider sits behind an interface with a fake, so the whole pipeline is tested end to
end without spending anything. CI runs lint and tests on every push, and a
[gitleaks](https://github.com/gitleaks/gitleaks) pre-commit hook blocks commits that
contain API keys.

Built phase by phase with [Claude Code](https://claude.com/claude-code): the spec is in
[`docs/SPEC.md`](docs/SPEC.md), the build log in [`docs/BUILD_PLAN.md`](docs/BUILD_PLAN.md),
and the project rules Claude Code works by in [`CLAUDE.md`](CLAUDE.md).

## License

[MIT](LICENSE)
