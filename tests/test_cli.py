import typer
from typer.testing import CliRunner

from reelfoundry.cli import app
from tests.conftest import ROOT

runner = CliRunner()


def test_cli_dry_run_and_status(studio):
    args = ["--studio", str(studio.root), "--config", str(ROOT / "config" / "pipeline.yaml")]
    r = runner.invoke(app, ["run", "bulldog-vs-cat", "--dry-run", *args])
    assert r.exit_code == 0, r.output
    assert "STORYBOARD_READY" in r.output

    r = runner.invoke(app, ["status", "--studio", str(studio.root)])
    assert "waiting for you" in r.output

    r = runner.invoke(app, ["approve", "bulldog-vs-cat", "--yes", *args])
    assert "CHARACTERS_READY" in r.output


def test_app_starts_the_web_app_and_review_is_an_old_alias(monkeypatch):
    import importlib.util
    import subprocess

    real_find = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda n, *a: object() if n == "streamlit" else real_find(n)
    )
    calls = []
    monkeypatch.setattr(subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    for name in ("app", "review"):
        r = runner.invoke(app, [name, "--no-browser", "--port", "8599"])
        assert r.exit_code == 0 and "Web app: http://localhost:8599" in r.output
    assert len(calls) == 2 and calls[0] == calls[1]
    assert calls[0][calls[0].index("--server.maxUploadSize") + 1] == "25"  # music; photos: 10
    assert calls[0][4].endswith("review_app.py")
    commands = typer.main.get_command(app).commands  # not the help text: CI colours it
    assert not commands["app"].hidden and commands["review"].hidden  # the old name is hidden
