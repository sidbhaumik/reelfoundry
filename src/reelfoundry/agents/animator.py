"""Agent 3 — Animator: one clip per shot from its keyframe (Gemini Omni Flash).

The keyframe is the clip's first frame; the approved character sheets go along as
references. The prompt is built only from the shot's storyboard fields (action, camera,
spoken lines with voice + delivery, SFX, ambience) and always says "no music".

Shots with spoken lines get several takes; a cheap Gemini model transcribes each one and
the take whose words best match the script wins (Claude can't hear audio). A clip that
keeps failing is retried with a softer prompt, then replaced by a Ken Burns pan of the
keyframe and the shot is marked FAILED. Clips and transcripts are cached by content hash.
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
from pathlib import Path

from reelfoundry.agents.art_director import SHEET_SECTIONS, revision_notes, slugify, style_text
from reelfoundry.agents.base import StepContext
from reelfoundry.budget import check_budget
from reelfoundry.models import Shot, SpokenLine, Storyboard
from reelfoundry.providers import ffmpeg
from reelfoundry.providers.cache import FileCache, content_hash
from reelfoundry.providers.video import (
    GeminiTranscriber,
    OmniVideoProvider,
    Transcriber,
    VideoGenError,
    VideoProvider,
    VideoQuotaError,
)

ASPECT = "9:16"
NO_MUSIC = "No music: no score, no soundtrack, no background music."
SOFTEN = [
    "",
    "Keep it gentle, playful, family-friendly cartoon slapstick: nobody gets hurt.",
    "Keep it gentle, playful, family-friendly cartoon slapstick: nobody gets hurt. "
    "Use simple, calm motion and a steady camera.",
]


class AnimatorError(RuntimeError):
    pass


_CAPS = re.compile(r"\b[A-Z][A-Z']+\b")


def spoken_text(text: str) -> tuple[str, list[str]]:
    """Lowercase capitalised emphasis ("Not on MY counter!") so the video model doesn't spell
    it out as letters; return the stressed words so the prompt can ask for the stress.
    Captions keep the original text."""
    stressed: list[str] = []

    def low(m: re.Match) -> str:
        stressed.append(m.group(0).lower())
        return m.group(0).lower()

    return _CAPS.sub(low, text), stressed


def voiced_lines(shot: Shot, mode: str) -> list[SpokenLine]:
    """Lines the video model should speak in this audio mode."""
    if mode == "elevenlabs":
        return []
    if mode == "hybrid":
        return [ln for ln in shot.lines if not ln.narrator]
    return list(shot.lines)


def video_prompt(
    shot: Shot, mode: str, sheet_names: list[str], style: str, soften: int = 0, notes: str = ""
):
    lines = [
        f"Animate this as one continuous {shot.duration_sec}-second vertical 9:16 shot. No cuts.",
        "The first image is the opening frame: start exactly from it and keep its characters, "
        "setting, lighting and art style.",
    ]
    if sheet_names:
        lines.append(
            "The other images are character reference sheets for "
            f"{', '.join(sheet_names)}, in that order. Keep each character on model "
            "throughout: proportions, colours, markings and accessories."
        )
    lines += [
        "",
        f"Action: {shot.action}",
        f"Camera: {shot.camera}",
        f"Mood: {shot.mood}",
        f"Motion: {shot.motion_prompt}",
    ]
    spoken = voiced_lines(shot, mode)
    if spoken:
        lines += ["", "Dialogue (say these exact words, nothing else):"]
        for ln in spoken:
            who = f"{ln.speaker} (voice-over, off screen)" if ln.narrator else ln.speaker
            text, stressed = spoken_text(ln.text)
            delivery = ln.delivery or "natural"
            if stressed:
                delivery += ". Stress the word" + ("s " if len(stressed) > 1 else " ")
                delivery += ", ".join(f"'{w}'" for w in stressed)
            lines.append(
                f'- At about {ln.start_sec:g}s, {who} says: "{text}". '
                f"Delivery: {delivery}. Voice: {ln.voice or 'natural'}."
            )
        lines.append("Mouths move only when a character speaks these lines.")
    else:
        lines += ["", "No dialogue, speech or voice-over."]
    if shot.sfx:
        lines.append(f"Sound effects: {'; '.join(shot.sfx)}.")
    if shot.ambience:
        lines.append(f"Ambience: {shot.ambience}.")
    lines.append(NO_MUSIC)
    if notes:  # gate-3 redo: also changes the cache key, so the redo is a new clip
        lines += ["", f"Fix from the review of the previous take (must be addressed): {notes}"]
    if style:
        lines += ["", "Style guide:", style]
    if SOFTEN[min(soften, len(SOFTEN) - 1)]:
        lines += ["", SOFTEN[min(soften, len(SOFTEN) - 1)]]
    return "\n".join(lines).strip()


def retry_schedule(video_cfg: dict) -> list[int]:
    """Soften level per attempt. Blocks are partly random (the same prompt can pass on a
    second try), so retry the unchanged prompt first, then soften step by step."""
    same = int(video_cfg.get("same_prompt_retries", 1))
    softer = int(video_cfg.get("max_retries", 2))
    return [0] * (1 + same) + list(range(1, softer + 1))


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def match_score(expected: str, heard: str) -> float:
    """0-1 similarity between the script and the transcript, word by word."""
    return difflib.SequenceMatcher(None, _words(expected), _words(heard)).ratio()


class Animator:
    """Animator protocol: clips/shot_XX.mp4 for each shot id."""

    def __init__(
        self, provider: VideoProvider | None = None, transcriber: Transcriber | None = None
    ):
        self.provider = provider
        self.transcriber = transcriber

    def _provider(self, ctx: StepContext) -> VideoProvider:
        if self.provider is None:
            self.provider = OmniVideoProvider(ctx.config.models.get("video", ""))
        return self.provider

    def _transcriber(self, ctx: StepContext) -> Transcriber:
        if self.transcriber is None:
            self.transcriber = GeminiTranscriber(ctx.config.models.get("transcribe", ""))
        return self.transcriber

    def run(self, ctx: StepContext, shot_ids: list[str]) -> None:
        p = ctx.paths
        sb = Storyboard.model_validate_json(p.shots_json.read_text())
        by_id = {s.id: s for s in sb.shots}
        report_file = p.clips / "clips.json"
        report = json.loads(report_file.read_text()) if report_file.exists() else {}
        order = [s.id for s in sb.shots]
        for i, sid in enumerate(shot_ids, 1):
            self._where = f"Clip {i} of {len(shot_ids)} ({sid})"
            report[sid] = self._shot(ctx, by_id[sid])
            report_file.parent.mkdir(parents=True, exist_ok=True)  # after every paid shot, so a
            report_file.write_text(json.dumps(report, indent=2) + "\n")  # stopped run still
            (p.clips / "clips.md").write_text(clips_md(report, order))  # shows what it made

    # ---------- one shot ----------

    def _shot(self, ctx: StepContext, shot: Shot) -> dict:
        p, cfg = ctx.paths, ctx.config
        vc = cfg.raw.get("video", {}) or {}
        mode = cfg.audio.mode
        resolution = str(vc.get("resolution", "720p"))
        rates = vc.get("cost_per_sec_usd", {}) or {}
        if resolution not in rates:
            raise AnimatorError(f"video.cost_per_sec_usd has no rate for {resolution}")
        cost = float(rates[resolution]) * shot.duration_sec
        max_images = int(vc.get("max_images", 5))

        keyframe = p.shots / f"{shot.id}.png"
        if not keyframe.exists():
            raise AnimatorError(f"{shot.id}: no keyframe at {keyframe}; run the keyframe step")
        sheets: dict[str, Path] = {}
        for name in shot.characters:
            sheet = p.library / slugify(name) / "sheet.png"
            if not sheet.exists():
                raise AnimatorError(f"{shot.id}: no approved sheet for {name} at {sheet}")
            sheets[name] = sheet
        names = list(sheets)[: max_images - 1]
        refs = [sheets[n] for n in names]
        style = style_text(p.library / "style_guide.md", SHEET_SECTIONS)

        spoken = voiced_lines(shot, mode)
        takes = max(1, int(vc.get("dialogue_variants", 1))) if spoken else 1
        clips = FileCache(p.root / "_cache" / "clips", suffix=".mp4")
        entry: dict = {"takes": [], "mode": mode}

        for t in range(1, takes + 1):
            self._take_label = getattr(self, "_where", f"Clip ({shot.id})") + (
                f", take {t} of {takes}" if takes > 1 else ""
            )
            take = self._take(
                ctx, shot, t, mode, names, refs, keyframe, style, cost, resolution, clips
            )
            entry["takes"].append(take)

        good = [tk for tk in entry["takes"] if tk.get("path")]
        out = p.clips / f"{shot.id}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        if not good:
            if str(vc.get("fallback", "ken_burns")) != "ken_burns":
                raise AnimatorError(f"{shot.id}: every attempt failed and no fallback is set")
            ffmpeg.ken_burns(keyframe, out, shot.duration_sec, *_size(resolution), cfg.reel.fps)
            ctx.state.shots[shot.id] = "FAILED"
            ctx.state.log(f"{shot.id}: video failed, using a Ken Burns pan of the keyframe")
            entry.update(pick=None, fallback="ken_burns")
            return entry

        pick = good[0]
        if len(good) > 1 and bool(vc.get("pick_takes_by_transcript", True)):
            pick = self._pick_take(ctx, shot, spoken, good)
        shutil.copy2(pick["path"], out)
        entry["pick"] = pick["take"]
        if pick.get("interaction_id"):
            ctx.state.interactions[shot.id] = pick["interaction_id"]
        ctx.state.log(f"{shot.id}: clip take {pick['take']} of {takes}")
        return entry

    def _take(self, ctx, shot, t, mode, names, refs, keyframe, style, cost, resolution, clips):
        vc = ctx.config.raw.get("video", {}) or {}
        provider = self._provider(ctx)
        params = {"aspect": ASPECT, "duration": shot.duration_sec, "res": resolution, "take": t}
        dest = ctx.paths.clips / "variants" / f"{shot.id}_t{t}.mp4"
        notes = revision_notes(ctx.state, shot.id)
        attempts = []
        for soften in retry_schedule(vc):
            prompt = video_prompt(shot, mode, names, style, soften=soften, notes=notes)
            key = content_hash(provider.model, prompt, [keyframe, *refs], params)
            attempts.append((soften, prompt, key))
        for soften, _, key in attempts:  # a softened take that worked before is free
            if clips.get(key):
                ctx.say(f"{self._take_label} (cached, free)")
                ctx.state.log(f"{shot.id} take {t}: cache hit, no cost")
                meta = clips.root / f"{key}.json"
                iid = (
                    json.loads(meta.read_text()).get("interaction_id", "") if meta.exists() else ""
                )
                entry = {"take": t, "path": str(clips.copy_to(key, dest)), "interaction_id": iid}
                return entry | ({"softened": soften} if soften else {})
        errors = []
        for attempt, (soften, prompt, key) in enumerate(attempts):
            meta = clips.root / f"{key}.json"
            check_budget(ctx.state, cost, ctx.config)
            ctx.say(self._take_label + (" (retry, softened prompt)" if attempt else ""))
            try:
                res = provider.generate(
                    prompt, keyframe, refs, ASPECT, shot.duration_sec, resolution
                )
            except VideoQuotaError:
                raise  # billing problem: never hide it behind retries or a fallback
            except VideoGenError as e:
                errors.append(str(e))
                ctx.state.log(f"{shot.id} take {t} attempt {attempt + 1} failed: {e}")
                continue
            clips.put(key, res.data)
            meta.write_text(json.dumps({"interaction_id": res.interaction_id}))
            label = f"clip {shot.id} take {t} ({provider.model} {resolution} {shot.duration_sec}s)"
            ctx.state.add_cost("animator", label, cost)
            entry = {"take": t, "path": str(clips.copy_to(key, dest))}
            entry["interaction_id"] = res.interaction_id
            if soften:
                entry["softened"] = soften
            return entry
        return {"take": t, "path": None, "errors": errors}

    def _pick_take(self, ctx, shot, spoken, good) -> dict:
        vc = ctx.config.raw.get("video", {}) or {}
        est = float(vc.get("transcribe_est_cost_usd", 0.002))
        expected = " ".join(ln.text for ln in spoken)
        cache = FileCache(ctx.paths.root / "_cache" / "transcripts", suffix=".txt")
        ctx.say(f"Checking what each take of {shot.id} says")
        try:
            tr = self._transcriber(ctx)
            for tk in good:
                key = content_hash(tr.model, "transcribe", [Path(tk["path"])], {})
                if hit := cache.get(key):
                    heard = hit.read_text()
                else:
                    check_budget(ctx.state, est, ctx.config)
                    heard = tr.transcribe(Path(tk["path"]))
                    cache.put(key, heard.encode())
                    ctx.state.add_cost("animator", f"transcribe {shot.id} take {tk['take']}", est)
                tk["heard"] = heard
                tk["match"] = round(match_score(expected, heard), 3)
        except VideoGenError as e:  # a failed check never blocks the pipeline
            ctx.state.log(f"{shot.id}: transcript check failed ({e}); using take 1")
            return good[0]
        # ties go to the less softened take (its prompt is the one the storyboard asked for)
        return max(good, key=lambda tk: (tk["match"], -tk.get("softened", 0)))


def _size(resolution: str) -> tuple[int, int]:
    """Portrait frame size for the Ken Burns fallback, matching the generated clips."""
    return {"360p": (360, 640), "720p": (720, 1280), "1080p": (1080, 1920), "4k": (2160, 3840)}.get(
        resolution, (720, 1280)
    )


def clips_md(report: dict, order: list[str]) -> str:
    lines = ["# Clips", "", "Every take is in `variants/`; the pick is `shot_XX.mp4`.", ""]
    for sid in (s for s in order if s in report):
        e = report[sid]
        if e.get("fallback"):
            lines += [f"## {sid}: FAILED, Ken Burns fallback", ""]
            for tk in e["takes"]:
                lines += [f"- take {tk['take']}: {err}" for err in tk.get("errors", [])]
            lines.append("")
            continue
        lines += [f"## {sid}: take {e['pick']}", ""]
        for tk in e["takes"]:
            if not tk.get("path"):
                lines.append(f"- take {tk['take']}: failed")
                continue
            bits = [f"take {tk['take']}"]
            if "match" in tk:
                bits.append(f'script match {tk["match"]:.0%}, heard: "{tk.get("heard", "")}"')
            if tk.get("softened"):
                bits.append(f"softened prompt (level {tk['softened']})")
            lines.append("- " + " — ".join(bits))
        lines.append("")
    return "\n".join(lines)
