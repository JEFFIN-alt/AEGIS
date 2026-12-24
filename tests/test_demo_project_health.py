"""Demo script smoke test: runs read-only on a tiny temp project."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_demo_runs_and_scores(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n\nHello.\n", encoding="utf-8")
    (tmp_path / "main.py").write_text("print('hi')\n", encoding="utf-8")
    out = subprocess.run(
        [sys.executable, str(ROOT / "demo_project_health.py"), str(tmp_path)],
        capture_output=True, text=True, timeout=120, cwd=ROOT,
    )
    assert out.returncode == 0, out.stderr
    assert "Health score:" in out.stdout
    assert "Nothing was changed" in out.stdout
