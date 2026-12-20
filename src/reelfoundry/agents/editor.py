"""Agent 4 — Editor: Claude writes the Edit Decision List, FFmpeg renders it.

Claude sees the storyboard, each clip's measured length and status, and the music library,
and returns an EdlDraft (trims, cuts/crossfades, caption timing, music choice). `check_edl`
validates it; Claude gets one repair round; if it still fails (or the call fails) the plain
`default_edl` is used and the review notes say so. The renderer builds the FFmpeg command
from the EDL in code — no LLM text ever reaches a shell.

Outputs in 03_review/<story>/: reel_vN.mp4, edl_vN.json, reel_vN_contact_sheet.png,
review_vN.md. Claude never sees or hears the clips: you judge those at gate 3.
"""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

from reelfoundry.agents import story_director as sd
from reelfoundry.agents.base import StepContext
from reelfoundry.agents.story_director import LLMCall, LLMResult, StoryDirectorError
from reelfoundry.budget import check_budget
from reelfoundry.config import Config
from reelfoundry.edit import (
    caption_window,
    check_edl,
    default_edl,
    placed,
    speech_window,
    total_sec,
)
from reelfoundry.models import Edl, EdlDraft, Storyboard
from reelfoundry.providers import ffmpeg
from reelfoundry.providers.captions import caption_png

MUSIC_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}


class EditorError(RuntimeError):
    pass


def call_claude(system: str, prompt: str, schema: dict, model: str, max_turns: int) -> LLMResult:
    """Module-level hook (tests block or replace it)."""
    return sd.call_claude(system, prompt, schema, model, max_turns)


SYSTEM = """You are the film editor of a short vertical (9:16) Instagram reel.
You get the approved storyboard, the real length of every generated clip, and the music
library. Return an edit decision list as JSON:
- clips: every shot exactly once, in storyboard order. Trim dead air at the head or tail
  (in_sec/out_sec in the clip's own time) to keep the pace tight, but never cut into a
  spoken line: each line's speech window is given; keep in_sec <= its start and
  out_sec >= its end. Keep at least 1s of every clip.
- transition: how a clip joins the NEXT one. Default to hard cuts (comedy and action live
  on cuts). Use a crossfade (<= 0.3s) only for a change of time or place. The last clip
  is always a cut.
- captions: one per spoken line, text copied word for word from the storyboard, timed to
  the speech window (clip time, inside the kept part, at least 1s on screen). A shot's
  caption field, if any, may also be shown.
- music: pick one library track that fits the mood, or null if none fits or the library
  is empty. gain_db between -30 and -6 (about -18 sits under dialogue; speech is ducked
  automatically). start_offset_sec picks where in the track to start.
- notes: one or two sentences on your choices.
The first shot is the hook: don't trim its first second. End on a frame that loops well."""


def library(cfg: Config) -> dict[str, float]:
    """Music files and their lengths. Music comes only from this folder (licensed, user's own)."""
    mc = cfg.raw.get("music", {}) or {}
    d = Path(mc.get("library_dir", "assets/music"))
    if not d.is_dir():
        return {}
    out = {}
    for f in sorted(d.iterdir()):
        if f.suffix.lower() in MUSIC_EXTS:
            out[f.name] = ffmpeg.probe_duration(f) or 0.0
    return {k: v for k, v in out.items() if v > 0}


def build_prompt(
    sb: Storyboard,
    durations: dict[str, float],
    status: dict[str, str],
    music: dict[str, float],
    cfg: Config,
    notes: str = "",
    previous: dict | None = None,
) -> str:
    rows = []
    for s in sb.shots:
        dur = durations[s.id]
        lines = [
            {"text": ln.text, "speaker": ln.speaker, "speech_window": speech_window(ln, dur, cfg)}
            for ln in s.lines
        ]
        rows.append(
            {
                "shot_id": s.id,
                "clip_sec": dur,
                "clip": "Ken Burns pan of the still (video failed)"
                if status.get(s.id) == "FAILED"
                else "generated video",
                "action": s.action,
                "camera": s.camera,
                "mood": s.mood,
                "lines": lines,
                "caption": s.caption,
                "hook": s.hook,
            }
        )
    parts = [
        f"Title: {sb.title}\nLogline: {sb.logline}\nPlanned length: {sb.total_sec}s "
        f"(max {cfg.reel.max_length_sec}s)",
        "Shots:\n" + json.dumps(rows, indent=1),
        "Music library (file: seconds):\n"
        + (json.dumps(music, indent=1) if music else "(empty: use null)"),
    ]
    if previous:
        parts.append("Previous edit (rejected):\n" + json.dumps(previous, indent=1))
    if notes:
        parts.append(f"Reviewer notes on the previous version (must be addressed):\n{notes}")
    return "\n\n".join(parts)


class Editor:
    """Editor protocol: render 03_review/<story>/reel_v{version}.mp4."""

    def __init__(self, llm: LLMCall | None = None):
        self.llm = llm

    def run(self, ctx: StepContext, version: int) -> None:
        p, cfg = ctx.paths, ctx.config
        if cfg.audio.mode != "native":
            raise EditorError(
                f"audio.mode {cfg.audio.mode!r} needs ElevenLabs voice-over, which is not built "
                "yet. Set audio.mode: native in config/pipeline.yaml."
            )
        sb = Storyboard.model_validate_json(p.shots_json.read_text())
        clips = {s.id: p.clips / f"{s.id}.mp4" for s in sb.shots}
        missing = [sid for sid, c in clips.items() if not c.exists()]
        if missing:
            raise EditorError(f"no clips for {', '.join(missing)}: run the Animator first")
        durations = {
            s.id: ffmpeg.probe_duration(clips[s.id]) or float(s.duration_sec) for s in sb.shots
        }
        music = library(cfg)
        draft, source, log = self._decide(ctx, sb, durations, music, version)
        edl = Edl(**draft.model_dump(), version=version, source=source)

        p.review.mkdir(parents=True, exist_ok=True)
        (p.review / f"edl_v{version}.json").write_text(edl.model_dump_json(indent=2) + "\n")
        reel = self._render(ctx, edl, clips, sb, durations, music)
        sheet = self._contact_sheet(ctx, edl, reel, version)
        lufs = ffmpeg.measure_loudness(reel)
        (p.review / f"review_v{version}.md").write_text(review_md(ctx, edl, sb, lufs, sheet, log))
        ctx.state.log(f"reel_v{version}: {total_sec(edl):g}s, {source} edit")

    # ---------- decide ----------

    def _decide(self, ctx, sb, durations, music, version) -> tuple[EdlDraft, str, list[str]]:
        cfg = ctx.config
        ec = cfg.raw.get("editor", {}) or {}
        est = float(ec.get("est_cost_usd", 0.10))
        max_turns = int(ec.get("max_turns", 4))
        model = cfg.models.get("editor", "")
        llm = self.llm or call_claude
        notes = next((r.notes for r in reversed(ctx.state.revisions)), "")
        prev_file = ctx.paths.review / f"edl_v{version - 1}.json"
        previous = json.loads(prev_file.read_text()) if (notes and prev_file.exists()) else None
        prompt = build_prompt(
            sb, durations, ctx.state.shots, music, cfg, notes=notes, previous=previous
        )
        schema = EdlDraft.model_json_schema()
        log: list[str] = []
        for attempt in range(2):  # first try + one repair
            check_budget(ctx.state, est, cfg)
            ctx.say("Claude writes the edit list" + (" (repair)" if attempt else ""))
            try:
                res = llm(SYSTEM, prompt, schema, model, max_turns)
            except StoryDirectorError as e:
                log.append(f"Claude call failed: {e}")
                break
            ctx.state.add_cost("editor", f"edl v{version} ({model})", res.cost_usd)
            try:
                draft = EdlDraft.model_validate(res.data or {})
            except ValueError as e:
                errs = [f"not a valid edit list: {e}"]
            else:
                errs = check_edl(draft, sb, durations, music, cfg)
                if not errs:
                    if attempt:
                        log.append("Claude's first edit had problems; the repaired one passed")
                    return draft, "claude", log
            log.append(f"attempt {attempt + 1}: " + "; ".join(errs))
            prompt += "\n\nYour edit list has these problems; fix all of them:\n- " + "\n- ".join(
                errs
            )
        log.append("used the default edit (full clips, cuts, captions from the storyboard)")
        ctx.state.log(f"editor: default edit for v{version}")
        return default_edl(sb, durations, music, cfg), "default", log

    # ---------- render ----------

    def _render(self, ctx, edl: Edl, clips, sb, durations, music) -> Path:
        p, cfg = ctx.paths, ctx.config
        cc = cfg.raw.get("captions", {}) or {}
        mc = cfg.raw.get("music", {}) or {}
        w, h = cfg.reel.width, cfg.reel.height
        segs = [
            ffmpeg.Segment(
                clips[c.shot_id],
                c.in_sec,
                c.out_sec,
                c.transition_sec if c.transition == "crossfade" else 0.0,
            )
            for c in edl.clips
        ]
        overlays = []
        cap_dir = p.review / f".captions_v{edl.version}"
        bottom = int(h * float(cc.get("bottom_pct", 0.80)))
        for i, cap in enumerate(edl.captions):
            png = caption_png(
                cap.text,
                cap_dir / f"cap_{i:02d}.png",
                w,
                str(cc.get("font", "") or ""),
                int(cc.get("size_px", 72)),
            )
            ph = Image.open(png).height
            a, b = caption_window(edl, cap)
            overlays.append(ffmpeg.Overlay(png, a, b, max(0, bottom - ph)))

        bed = None
        if edl.music:
            windows = []
            for pl in placed(edl):
                shot = next(s for s in sb.shots if s.id == pl.clip.shot_id)
                off = pl.reel_start - pl.clip.in_sec
                for ln in shot.lines:
                    a, b = speech_window(ln, durations[shot.id], cfg)
                    windows.append((round(a + off, 3), round(b + off, 3)))
            mdir = Path(mc.get("library_dir", "assets/music"))
            bed = ffmpeg.MusicBed(
                mdir / edl.music.track,
                offset=edl.music.start_offset_sec,
                gain_db=edl.music.gain_db,
                duck_db=float(mc.get("duck_db", -12)),
                duck_windows=windows,
                ramp=float(mc.get("duck_ramp_sec", 0.2)),
                fade_out=float(mc.get("fade_out_sec", 1.5)),
            )
        out = p.review / f"reel_v{edl.version}.mp4"
        ctx.say("Rendering with FFmpeg")
        cmd = ffmpeg.render_cmd(
            ffmpeg.ffmpeg_bin(),
            segs,
            out,
            width=w,
            height=h,
            fps=cfg.reel.fps,
            lufs=cfg.audio.loudness_lufs,
            overlays=overlays,
            music=bed,
        )
        ffmpeg.run(cmd)
        return out

    def _contact_sheet(self, ctx, edl: Edl, reel: Path, version: int) -> Path | None:
        """One frame from the middle of each clip, labelled. Best effort: never blocks."""
        p = ctx.paths
        tmp = p.review / f".frames_v{version}"
        try:
            frames = []
            for i, pl in enumerate(placed(edl)):
                f = tmp / f"{i:02d}.png"
                tmp.mkdir(parents=True, exist_ok=True)
                at = pl.reel_start + pl.duration / 2
                ffmpeg.run(ffmpeg.frame_cmd(ffmpeg.ffmpeg_bin(), reel, at, f, 270))
                frames.append((pl, Image.open(f).convert("RGB")))
            fw, fh = frames[0][1].size
            sheet = Image.new("RGB", (fw * len(frames), fh + 40), (20, 20, 20))
            d = ImageDraw.Draw(sheet)
            for i, (pl, im) in enumerate(frames):
                sheet.paste(im, (i * fw, 40))
                label = f"{pl.clip.shot_id} {pl.reel_start:.1f}s +{pl.duration:.1f}s"
                d.text((i * fw + 8, 12), label, fill=(240, 240, 240))
            out = p.review / f"reel_v{version}_contact_sheet.png"
            sheet.save(out)
            return out
        except Exception as e:  # noqa: BLE001 — a missing contact sheet never blocks review
            ctx.state.log(f"contact sheet skipped: {e}")
            return None


def review_md(ctx, edl: Edl, sb: Storyboard, lufs, sheet, log: list[str]) -> str:
    cfg, st = ctx.config, ctx.state
    failed = [sid for sid, s in st.shots.items() if s == "FAILED"]
    lines = [
        f"# {sb.title}: reel v{edl.version}",
        "",
        f"- Length: {total_sec(edl):g}s ({len(edl.clips)} shots)",
        f"- Edit: {'Claude' if edl.source == 'claude' else 'default (Claude edit not usable)'}"
        + (f": {edl.notes}" if edl.notes else ""),
        f"- Music: {edl.music.track} at {edl.music.gain_db:g} dB" if edl.music else "- Music: none",
        f"- Loudness: {lufs:g} LUFS (target {cfg.audio.loudness_lufs:g})"
        if lufs is not None
        else "- Loudness: not measured",
        f"- Ken Burns fallbacks (video failed): {', '.join(failed)}"
        if failed
        else "- Ken Burns fallbacks: none",
        f"- Contact sheet: {sheet.name}" if sheet else "- Contact sheet: not made",
        f"- Total cost so far: ${st.cost_usd:.2f}",
        "",
        "## Cuts",
        "",
    ]
    for pl in placed(edl):
        c = pl.clip
        join = f"crossfade {c.transition_sec:g}s" if c.transition == "crossfade" else "cut"
        lines.append(
            f"- {c.shot_id}: {pl.reel_start:.2f}s, keeps {c.in_sec:g}-{c.out_sec:g}s, then {join}"
        )
    if log:
        lines += ["", "## Editor log", ""] + [f"- {x}" for x in log]
    lines += [
        "",
        "Approve: `reel approve <story>`. Reject with notes, e.g. "
        '`reel reject <story> --notes "shot 3: line is cut off"`.',
    ]
    return "\n".join(lines).replace("<story>", st.story) + "\n"
