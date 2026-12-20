"""FFmpeg helpers. Commands are built as argument lists (testable) and run via subprocess."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


class FFmpegError(RuntimeError):
    pass


def ffmpeg_bin() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise FFmpegError("ffmpeg not found: install it (macOS: brew install ffmpeg)")
    return path


def ken_burns_cmd(
    ff: str, image: Path, out: Path, duration_sec: float, width: int, height: int, fps: int
) -> list[str]:
    """A slow push-in on a still, with a silent stereo track so clips can be joined later."""
    frames = max(1, round(duration_sec * fps))
    step = 0.12 / frames  # zoom from 1.0 to 1.12 across the clip
    vf = (
        f"[0:v]scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
        f"crop={width * 2}:{height * 2},"
        f"zoompan=z='min(zoom+{step:.6f},1.12)':d={frames}:"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={fps},"
        "format=yuv420p[v]"
    )
    return [
        ff, "-y", "-loglevel", "error",
        "-loop", "1", "-i", str(image),
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-filter_complex", vf, "-map", "[v]", "-map", "1:a",
        "-t", f"{duration_sec:g}", "-r", str(fps),
        "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-shortest",
        str(out),
    ]  # fmt: skip


def run(cmd: list[str]) -> None:
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as e:
        raise FFmpegError(f"ffmpeg failed: {e.stderr.strip()[-500:]}") from e


def ken_burns(image: Path, out: Path, duration_sec: float, width: int, height: int, fps: int):
    out.parent.mkdir(parents=True, exist_ok=True)
    run(ken_burns_cmd(ffmpeg_bin(), image, out, duration_sec, width, height, fps))
    return out


def capture(cmd: list[str]) -> str:
    """Run a command and return stdout + stderr (probes and measurements)."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        raise FFmpegError(f"{cmd[0]} failed: {e}") from e
    return (r.stdout or "") + (r.stderr or "")


def probe_duration(path: Path) -> float | None:
    """Container duration in seconds, or None if it can't be read."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    out = capture([ffprobe, "-v", "error", "-show_entries", "format=duration",
                   "-of", "default=nw=1:nk=1", str(path)]).strip()  # fmt: skip
    try:
        return round(float(out.splitlines()[0]), 3)
    except (ValueError, IndexError):
        return None


def audio_duration(path: Path) -> float | None:
    """Seconds of the first audio stream, or None if the file has no readable audio."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    out = capture([ffprobe, "-v", "error", "-select_streams", "a:0",
                   "-show_entries", "stream=codec_type:format=duration",
                   "-of", "default=nw=1", str(path)])  # fmt: skip
    if "codec_type=audio" not in out:
        return None
    m = re.search(r"^duration=([0-9.]+)", out, re.M)
    return round(float(m.group(1)), 3) if m else None


def measure_loudness(path: Path) -> float | None:
    """Integrated loudness (LUFS) of a rendered file, or None."""
    try:
        out = capture([ffmpeg_bin(), "-hide_banner", "-nostats", "-i", str(path), "-af",
                       "loudnorm=print_format=json", "-f", "null", "-"])  # fmt: skip
    except FFmpegError:
        return None
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", out)
    try:
        return round(float(json.loads(m.group(0))["input_i"]), 1) if m else None
    except (ValueError, KeyError):
        return None


def frame_cmd(ff: str, video: Path, at_sec: float, out: Path, width: int) -> list[str]:
    return [ff, "-y", "-loglevel", "error", "-ss", f"{at_sec:.3f}", "-i", str(video),
            "-frames:v", "1", "-vf", f"scale={width}:-2", str(out)]  # fmt: skip


# ---------- reel renderer (EDL → one FFmpeg command) ----------


@dataclass
class Segment:
    path: Path
    in_sec: float
    out_sec: float
    crossfade_after: float = 0.0  # crossfade into the next segment; 0 = cut

    @property
    def duration(self) -> float:
        return round(self.out_sec - self.in_sec, 3)


@dataclass
class Overlay:
    png: Path
    start: float  # reel time
    end: float
    y: int  # top edge in the frame


@dataclass
class MusicBed:
    path: Path
    offset: float = 0.0
    gain_db: float = -18.0
    duck_db: float = -12.0  # extra reduction while someone speaks
    duck_windows: list[tuple[float, float]] = field(default_factory=list)  # reel time
    ramp: float = 0.2
    fade_out: float = 1.5


def _duck_expr(windows: list[tuple[float, float]], duck_db: float, ramp: float) -> str:
    """Volume expression: 1 normally, ramping down to duck_db inside each speech window."""
    if not windows:
        return "1"
    g = 10 ** (duck_db / 20)
    r = max(ramp, 0.01)
    parts = [f"clip(min((t-{a - r:.3f})/{r:.3f},({b + r:.3f}-t)/{r:.3f}),0,1)" for a, b in windows]
    inner = parts[0]
    for part in parts[1:]:
        inner = f"max({inner},{part})"
    return f"1-{1 - g:.4f}*{inner}"


def reel_total(segments: list[Segment]) -> float:
    return round(
        sum(s.duration for s in segments) - sum(s.crossfade_after for s in segments[:-1]), 3
    )


def render_cmd(
    ff: str,
    segments: list[Segment],
    out: Path,
    *,
    width: int,
    height: int,
    fps: int,
    lufs: float,
    overlays: list[Overlay] | None = None,
    music: MusicBed | None = None,
    audio_fade_out: float = 0.3,
) -> list[str]:
    """Deterministic FFmpeg command for a reel: trims, cuts/crossfades, per-clip loudness,
    optional ducked music bed, caption overlays, final loudness. No LLM text goes in here."""
    overlays = overlays or []
    total = reel_total(segments)
    inputs: list[str] = []
    graph: list[str] = []
    for i, s in enumerate(segments):
        inputs += ["-i", str(s.path)]
        d = s.duration
        graph.append(
            f"[{i}:v]trim=start={s.in_sec:.3f}:end={s.out_sec:.3f},setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={fps},format=yuv420p,setsar=1[v{i}]"
        )
        graph.append(
            f"[{i}:a]atrim=start={s.in_sec:.3f}:end={s.out_sec:.3f},asetpts=PTS-STARTPTS,"
            "aformat=sample_rates=48000:channel_layouts=stereo,"
            "loudnorm=I=-16:TP=-2:LRA=7,aresample=48000,"  # even out voices between clips
            f"apad=whole_dur={d:.3f},atrim=end={d:.3f}[a{i}]"
        )
    v, a, acc = "v0", "a0", segments[0].duration
    for i in range(1, len(segments)):
        xf = segments[i - 1].crossfade_after
        if xf > 0:
            graph.append(
                f"[{v}][v{i}]xfade=transition=fade:duration={xf:.3f}:offset={acc - xf:.3f}[xv{i}]"
            )
            graph.append(f"[{a}][a{i}]acrossfade=d={xf:.3f}[xa{i}]")
            acc += segments[i].duration - xf
        else:
            graph.append(f"[{v}][v{i}]concat=n=2:v=1:a=0[xv{i}]")
            graph.append(f"[{a}][a{i}]concat=n=2:v=0:a=1[xa{i}]")
            acc += segments[i].duration
        v, a = f"xv{i}", f"xa{i}"

    n = len(segments)
    for k, o in enumerate(overlays):
        inputs += ["-i", str(o.png)]
        graph.append(
            f"[{v}][{n + k}:v]overlay=x=0:y={o.y}:"
            f"enable='between(t,{o.start:.3f},{o.end:.3f})'[ov{k}]"
        )
        v = f"ov{k}"

    if music:
        m = n + len(overlays)
        inputs += ["-stream_loop", "-1", "-ss", f"{music.offset:.3f}", "-i", str(music.path)]
        fade_st = max(0.0, total - music.fade_out)
        graph.append(
            f"[{m}:a]atrim=end={total:.3f},asetpts=PTS-STARTPTS,"
            "aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume={music.gain_db:g}dB,"
            f"volume='{_duck_expr(music.duck_windows, music.duck_db, music.ramp)}':eval=frame,"
            f"afade=t=out:st={fade_st:.3f}:d={music.fade_out:.3f}[mus]"
        )
        graph.append(f"[{a}][mus]amix=inputs=2:duration=first:normalize=0[mix]")
        a = "mix"
    fade_st = max(0.0, total - audio_fade_out)
    graph.append(
        f"[{a}]loudnorm=I={lufs:g}:TP=-1.5:LRA=11,aresample=48000,"
        f"afade=t=out:st={fade_st:.3f}:d={audio_fade_out:.3f}[aout]"
    )
    return [
        ff, "-y", "-loglevel", "error", *inputs,
        "-filter_complex", ";".join(graph),
        "-map", f"[{v}]", "-map", "[aout]",
        "-t", f"{total:.3f}", "-r", str(fps),
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        str(out),
    ]  # fmt: skip
