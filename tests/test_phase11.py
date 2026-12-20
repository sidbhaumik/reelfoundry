"""Phase 11: setup check, live progress, music from the web app."""

import shutil
import subprocess

import pytest
from typer.testing import CliRunner

from reelfoundry.agents import editor
from reelfoundry.cli import app
from reelfoundry.config import Config
from reelfoundry.music import redo_note, safe_name, save_track
from reelfoundry.providers.ffmpeg import capture as REAL_CAPTURE  # before conftest patches it
from reelfoundry.setup import MUSIC_EXTS, blockers, checks, report

from .conftest import ROOT, _button

STORY = "bulldog-vs-cat"
KEYS = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "ELEVENLABS_API_KEY")
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs FFmpeg")


@pytest.fixture
def no_keys(monkeypatch):
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def cfg(tmp_path, config):
    """The real config, with the music library in a temp folder."""
    raw = dict(config.raw) | {"music": {"library_dir": str(tmp_path / "music")}}
    return Config(reel=config.reel, budget=config.budget, audio=config.audio, raw=raw)


# ---------- setup ----------


def test_keys_are_checked_but_never_shown(cfg, monkeypatch, no_keys):
    monkeypatch.setenv("GEMINI_API_KEY", "gm-secret-value-123")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-value-456")
    text = report(cfg)
    assert "secret-value" not in text
    assert "✓ Gemini key: GEMINI_API_KEY is set" in text
    assert "✓ Claude key: ANTHROPIC_API_KEY is set" in text


def test_missing_keys_block_real_runs_only(cfg, no_keys):
    assert [c.name for c in blockers(cfg, dry_run=False)] == ["Gemini key"]
    assert blockers(cfg, dry_run=True) == []
    claude = next(c for c in checks(cfg) if c.name == "Claude key")
    assert claude.level == "warn"  # Claude Code may be signed in: can't tell without a call


def test_missing_ffmpeg_blocks_even_dry_runs(cfg, monkeypatch, no_keys):
    monkeypatch.setattr("reelfoundry.setup.shutil.which", lambda _: None)
    assert {c.name for c in blockers(cfg, dry_run=True)} == {"FFmpeg", "FFprobe"}


def test_elevenlabs_is_checked_only_when_its_mode_is_on(cfg, no_keys):
    assert "ElevenLabs key" not in {c.name for c in checks(cfg)}
    cfg.audio.mode = "hybrid"
    assert "ElevenLabs key" in {c.name for c in blockers(cfg, dry_run=False)}


def test_music_and_budget_lines(cfg, tmp_path):
    music = next(c for c in checks(cfg) if c.name == "Music")
    assert music.ok and music.detail.startswith("optional, none added")  # never a warning
    (tmp_path / "music").mkdir()
    (tmp_path / "music" / "bed.mp3").write_bytes(b"x")
    (tmp_path / "music" / "notes.txt").write_text("not music")
    assert next(c for c in checks(cfg) if c.name == "Music").detail.startswith("1 track in")
    assert "per story" in next(c for c in checks(cfg) if c.name == "Budget").detail


def test_setup_and_editor_agree_on_music_types():
    assert MUSIC_EXTS == editor.MUSIC_EXTS


def test_reel_check(monkeypatch, no_keys):
    r = CliRunner().invoke(app, ["check", "--config", str(ROOT / "config/pipeline.yaml")])
    assert r.exit_code == 0 and "✗ Gemini key" in r.output
    assert "Ready for dry runs. Real runs need the missing keys above." in r.output
    monkeypatch.setattr("reelfoundry.setup.shutil.which", lambda _: None)
    r = CliRunner().invoke(app, ["check", "--config", str(ROOT / "config/pipeline.yaml")])
    assert r.exit_code == 1 and "install FFmpeg first" in r.output


# ---------- progress ----------


def test_a_dry_run_reports_each_stage_with_money_spent(orch):
    lines = []
    orch.on_progress = lines.append
    orch.run(STORY, dry_run=True)
    orch.approve(STORY)
    orch.approve(STORY)
    assert lines == [
        "Writing the storyboard  ·  $0.00 spent",
        "Character sheets  ·  $0.00 spent",
        "Keyframes for 6 shots  ·  $0.00 spent",
        "Clips for 6 shots  ·  $0.00 spent",
        "Editing reel v1  ·  $0.00 spent",
    ]
    lines.clear()
    orch.approve(STORY)
    assert lines == ["Writing the Instagram post  ·  $0.00 spent"]


def test_a_broken_display_never_stops_a_run(orch):
    def closed_tab(_):
        raise RuntimeError("the browser went away")

    orch.on_progress = closed_tab
    state = orch.run(STORY, dry_run=True)
    assert state.stage.value == "STORYBOARD_READY" and orch.on_progress is None


def test_no_listener_no_output(orch, capsys):
    orch.run(STORY, dry_run=True)
    assert capsys.readouterr().out == ""


# ---------- music ----------


@pytest.fixture
def real_probe(monkeypatch):
    """conftest blanks out FFmpeg calls; these tests need the real FFprobe answer."""
    monkeypatch.setattr("reelfoundry.providers.ffmpeg.capture", REAL_CAPTURE)


def _tone(tmp_path, seconds: float, ext: str = ".mp3") -> bytes:
    out = tmp_path / f"tone{ext}"
    tone = f"sine=frequency=440:duration={seconds}"
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", tone, str(out)]
    subprocess.run(cmd, check=True)
    return out.read_bytes()


@needs_ffmpeg
def test_a_licensed_track_joins_the_library_and_never_overwrites(cfg, tmp_path, real_probe):
    data = _tone(tmp_path, 6)
    track, problems = save_track(cfg, "My Calm Bed (final).MP3", data, licensed=True)
    assert problems == [] and track.name == "my-calm-bed-final.mp3"
    again, _ = save_track(cfg, "My Calm Bed (final).MP3", data, licensed=True)
    assert again.name == "my-calm-bed-final-2.mp3" and track.read_bytes() == data
    assert redo_note(track) == (
        "Re-edit only, no new pictures or clips: use the music track my-calm-bed-final.mp3."
    )


@needs_ffmpeg
def test_music_problems_in_plain_words(cfg, tmp_path, monkeypatch, real_probe):
    assert save_track(cfg, "a.mp3", _tone(tmp_path, 6), licensed=False)[1] == [
        "Tick the box to confirm you own this track or may use it"
    ]
    assert save_track(cfg, "a.mid", b"MThd", licensed=True)[1] == [
        "a.mid: use an MP3, WAV, M4A, AAC, FLAC or OGG file"
    ]
    assert save_track(cfg, "a.mp3", b"not audio at all", licensed=True)[1] == [
        "a.mp3: no audio found in this file"
    ]
    assert save_track(cfg, "beep.wav", _tone(tmp_path, 2, ".wav"), licensed=True)[1] == [
        "beep.wav: only 2.0s long; a music bed needs 5s or more"
    ]
    monkeypatch.setattr("reelfoundry.music.MAX_MB", 0)
    assert save_track(cfg, "a.mp3", b"x", licensed=True)[1] == ["a.mp3: larger than 0 MB"]
    assert not (tmp_path / "music").exists()


def test_safe_names():
    assert safe_name("../../etc/Passwd.WAV") == "passwd.wav"
    assert safe_name("???.mp3") == "track.mp3"


# ---------- the web app ----------


def test_setup_panel_lists_the_checks(page):
    at = page()
    assert not at.exception
    assert any(e.label.startswith("Setup") for e in at.sidebar.expander)
    shown = " ".join(c.value for c in at.sidebar.caption)
    assert "**FFmpeg**" in shown and "**Budget**" in shown


def test_real_runs_are_greyed_out_without_keys(page, monkeypatch):
    monkeypatch.setattr("reelfoundry.setup._set", lambda *names: False)
    at = page()
    assert not _button(at, "run").disabled  # Dry run is ticked: no keys needed
    at.checkbox(key="dry").uncheck().run()
    assert _button(at, "run").disabled
    assert any("Gemini key missing" in w.value for w in at.warning)


def test_gate_3_offers_music(page, orch):
    orch.run(STORY, dry_run=True)
    orch.approve(STORY)
    orch.approve(STORY)
    at = page()
    assert not at.exception
    assert any(e.label == "Optional: add music" for e in at.expander)
    assert any(b.key == "gate3_music_add" and b.disabled for b in at.button)  # no file yet
