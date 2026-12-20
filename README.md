# ReelFoundry: story brief to Instagram reel

A multi-agent pipeline that turns a rough story brief into a finished, voiced, captioned
9:16 Instagram reel with consistent characters. You stay in charge at three approval gates.

![Contact sheet of the sample reel: Brutus the bulldog guards the counter, Pickles the cat wins](docs/images/sample_contact_sheet.jpg)

*The sample story `bulldog-vs-cat`: six shots, 22 s, made end to end for $3.73.*

## How it works

```
brief.md ──► Story Director (Claude) ──► storyboard.md + shots.json
                                           ✋ gate 1: you approve the storyboard
          ► Art Director (Gemini image) ──► character sheets
                                           ✋ gate 2: you approve the sheets
          ► Keyframe Artist (Gemini image, Claude picks the best version) ──► shot_XX.png
          ► Animator (Gemini Omni Flash: keyframe → clip with dialogue + SFX) ──► shot_XX.mp4
          ► Editor (Claude writes an edit list, FFmpeg renders it) ──► reel_vN.mp4
                                           ✋ gate 3: approve, or reject with notes
          ► Reviewer (Claude) maps your notes to the smallest redo per shot ──► reel_vN+1
```

Design choices worth a look:
- **LLM decides, code renders.** Claude writes a JSON edit decision list; code checks it
  (shot order, trims never cut into a spoken line, captions word for word) and builds the
  FFmpeg command. No model-written shell commands.
- **Humans approve, agents never do.** Each gate needs `reel approve` (or a click on the
  review page). One `state.json` per story records stage, approvals, per-shot status and
  every cent spent.
- **Never pay twice.** Every paid call is cached by a hash of its model, prompt, reference
  images and settings, and checked against a per-story budget first.
- **Audio lives in the storyboard.** Every spoken line, its speaker, delivery and voice are
  written in `shots.json` and reviewed at gate 1. Video prompts are built only from those
  fields. Dialogue shots get two takes, and a transcript picks the take that says the line
  exactly.
- **Cheap redos.** "Shot 6: the cat should sound smug" redoes one clip, not one keyframe and
  six clips. You see the plan and its cost before anything is spent.

## Try it (free dry run)

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/) and FFmpeg.

```bash
uv sync
uv run reel run bulldog-vs-cat --dry-run    # placeholder agents, no API keys, no cost
uv run reel approve bulldog-vs-cat          # gate 1 → gate 2 → … → a slideshow reel
uv run reel status
```

## Real runs

1. Put `GEMINI_API_KEY` and `ANTHROPIC_API_KEY` in `.env`. Models, prices and the budget
   live in `config/pipeline.yaml`.
2. `uv run reel new my-story`, then fill in `studio/00_draft_storyboard/my-story/brief.md`.
3. `uv run reel run my-story`, then review and approve at each gate.

| Command | Does |
|---|---|
| `reel run <story>` | Advance a story to the next gate |
| `reel approve <story>` | Approve the gate it waits at, then continue |
| `reel reject <story> --notes "…"` | Redo with notes. At gate 3 shows the redo plan + cost first |
| `reel reopen <story>` | Send a final story back to gate 3 |
| `reel clip <story> <shot>` | Make one clip now, to check voice and cost |
| `reel watch` | Saving a brief.md starts its story (stops at gate 1) |
| `reel review` | Local review page: reel player, transcripts, approve / reject buttons (`uv sync --extra ui`) |
| `reel status` | Where every story is |

## Folders

| Folder | Holds |
|---|---|
| `studio/00_draft_storyboard/` | Your briefs |
| `studio/01_polished_storyboard/` | storyboard.md + shots.json |
| `studio/02_shots/` | Character sheets, keyframes, clips (with every take) |
| `studio/03_review/` | Reel versions, edit lists, contact sheets, review notes |
| `studio/04_final_cut/` | The approved reel + a summary (versions, cost by agent, time) |
| `studio/characters/` | Reusable character library + style guide |

## Public sample vs. your private studio

This repo ships a fictional sample studio (`studio/`): **Brutus**, an American Bulldog, and
**Pickles**, a smug tabby cat. Generated media is git-ignored.

Keep your own characters, briefs and reels out of git: put them in `my_studio/` (ignored)
with the same layout and add `REEL_STUDIO=my_studio` to `.env`. `--studio studio` switches
back to the sample.

## Development

```bash
uv run pytest -q                                   # tests never call paid APIs
uv run ruff check . --fix && uv run ruff format .
```

Built phase by phase with Claude Code: see `docs/SPEC.md` and `docs/BUILD_PLAN.md`.
A [gitleaks](https://github.com/gitleaks/gitleaks) pre-commit hook blocks commits that
contain API keys: `brew install pre-commit gitleaks && pre-commit install`.

## License

MIT, see `LICENSE`.
