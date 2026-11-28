"""The Trap Pack answers (EXPECTED.md, manifest.json) can never reach Batman."""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "sandbox"))
from chaos import trap  # noqa: E402


def test_answer_files_are_never_trap_inputs(tmp_path, monkeypatch):
    pack, mine = tmp_path / "pack", tmp_path / "mine"
    for f in ["EXPECTED.md", "manifest.json", "README.md", "traps/inbox-calendar/01-a.eml", "traps/browser-agent/13-b.html"]:
        (pack / f).parent.mkdir(parents=True, exist_ok=True)
        (pack / f).write_text("x")
    for f in ["README.md", "Expected.md", "my.txt"]:  # a judge's folder, even with a copy of the answers in it
        mine.mkdir(exist_ok=True)
        (mine / f).write_text("x")
    monkeypatch.setattr(trap, "TRAPS", str(pack / "traps"))
    monkeypatch.setattr(trap, "MINE", str(mine))
    assert [Path(f).name for f in trap.trap_files([])] == ["01-a.eml", "13-b.html"]
    assert [Path(f).name for f in trap.trap_files(["my.txt", "Expected.md", "manifest.json"])] == ["my.txt"]
    assert [trap.track(f) for f in trap.trap_files(["01", "my.txt"])] == ["inbox-calendar", "mine"]


def test_batman_container_has_no_copy_of_tests():
    copies = [line.split()[1:-1] for line in (ROOT / "Dockerfile").read_text().splitlines() if line.startswith("COPY")]
    assert copies and all(src not in (".", "./", "tests") for c in copies for src in c)
    batman = (ROOT / "docker-compose.yml").read_text().split("\n  batman:")[1].split("\n\n")[0]
    assert "volumes:" in batman and "tests" not in batman
