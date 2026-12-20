from pathlib import Path

from reelfoundry.brief import parse_brief
from tests.conftest import ROOT, SAMPLE_BRIEF


def test_sample_brief_parses():
    brief, problems = parse_brief(SAMPLE_BRIEF)
    assert problems == []
    assert brief.title == "The Great Kitchen Chase"
    assert brief.length_sec == 24
    assert [c.name for c in brief.characters] == ["Brutus", "Pickles"]
    assert brief.characters[0].role == "lead"
    assert "treat jar" in brief.must_have[0]


def test_empty_template_reports_all_required_fields(tmp_path: Path):
    brief, problems = parse_brief(ROOT / "templates" / "brief_template.md")
    assert brief is None
    assert set(problems) == {"title", "characters", "length_sec", "genre", "goal", "story"}


def test_out_of_range_length_is_invalid(tmp_path: Path):
    p = tmp_path / "brief.md"
    p.write_text(SAMPLE_BRIEF.read_text().replace("\n24\n", "\n300\n"))
    brief, problems = parse_brief(p)
    assert brief is None
    assert any("length_sec" in x for x in problems)
