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
