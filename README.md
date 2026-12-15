# ReelForge — story brief to Instagram reel

Four agents turn a rough story into a voiced, captioned 9:16 reel with consistent characters.
You approve at three gates: storyboard, character sheets, final cut.

## Try it now (free dry run)
```bash
uv sync
uv run reel run bulldog-vs-cat --dry-run      # then: reel approve / reel reject / reel status
```
Placeholder agents walk the story through every folder and gate. With ffmpeg installed you
get a watchable slideshow reel in `studio/03_review/`.

## How you use it (once built)
1. Copy `templates/brief_template.md` to `studio/00_draft_storyboard/<story>/brief.md` and fill it in.
2. `uv run reel run studio/00_draft_storyboard/<story>`
3. Review `studio/01_polished_storyboard/<story>/storyboard.md` → `uv run reel approve <story>`
4. Review character sheets → `uv run reel approve <story>`
5. Watch `studio/03_review/<story>/reel_v1.mp4` → `reel approve` (moves to `04_final_cut/`)
   or `reel reject <story> --notes "shot 3: Pickles looks too realistic"`

## Folders
| Folder | Holds |
|---|---|
| `studio/00_draft_storyboard/` | Your briefs |
| `studio/01_polished_storyboard/` | storyboard.md + shots.json (Agent 1) |
| `studio/02_shots/` | Character sheets, shot images and clips (Agents 2 & 3) |
| `studio/03_review/` | Edited reel versions for your review (Agent 4) |
| `studio/04_final_cut/` | Approved reels |
| `studio/characters/` | Reusable character library + style guide |

Status: scaffolding. Built phase by phase with Claude Code — see `docs/BUILD_PLAN.md`.

## Public sample vs. your private studio
This repo ships a fictional sample studio (`studio/`): **Brutus**, an American Bulldog, and
**Pickles**, a smug tabby cat, in the brief `bulldog-vs-cat`.

Keep your own characters, briefs and reels out of git:
1. Put them in `my_studio/` (git-ignored) with the same layout as `studio/`.
2. Add `REEL_STUDIO=my_studio` to `.env`. Every `reel` command then uses it by default;
   `--studio studio` switches back to the sample.

`my_studio/` can be its own private git repo for backup (`cd my_studio && git init`).

## Secret scanning
A [gitleaks](https://github.com/gitleaks/gitleaks) pre-commit hook blocks commits that
contain API keys: `brew install pre-commit gitleaks && pre-commit install`.

## License
MIT — see `LICENSE`.

