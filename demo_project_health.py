"""AEGIS demo: Project Health in one command.

Usage:
    python demo_project_health.py [path-to-project]

Default path is the current folder. Read-only: nothing in the scanned
project is changed, no tests are executed, no model or network is used.
This is the same deterministic scanner the full AEGIS app uses behind
its proposal/approval workflow, shown here without the server so the
core idea is visible in 10 seconds: AI can suggest, Python decides.
"""
from __future__ import annotations

import sys
from pathlib import Path

from aegis.workflows import project_health as ph

CHECKS = [
    ("Structure", ph.scan_structure),
    ("Docs / README", ph.scan_docs),
    ("License", ph.scan_license),
    ("Dependencies", ph.scan_dependencies),
    ("CI", ph.scan_ci),
    ("Tests present", ph.scan_tests),
    ("Large files", ph.scan_large_files),
    ("Secrets scan", ph.scan_secrets),
    ("Git", ph.scan_git),
]

ICON = {"ok": "✅", "info": "ℹ️ ", "warning": "⚠️ ", "missing": "❌", "error": "❌"}
SCORE = {"ok": 1.0, "info": 0.8, "warning": 0.5, "missing": 0.0, "error": 0.0}


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    if not root.is_dir():
        print(f"Not a folder: {root}")
        return 2

    print("=" * 62)
    print("  AEGIS — Project Health demo (read-only, offline)")
    print(f"  Project: {root.name}")
    print("=" * 62)

    results = []
    for label, scan in CHECKS:
        try:
            result = scan(root)
        except Exception as exc:  # one bad check must not kill the demo
            result = {"check": label, "status": "error", "message": str(exc)}
        results.append(result)
        icon = ICON.get(result.get("status", ""), "• ")
        print(f"{icon} {label:<16} {result.get('status', '?'):<8} {result.get('message', '')}")

    score = round(100 * sum(SCORE.get(r.get("status", ""), 0) for r in results) / len(results))
    print("-" * 62)
    print(f"  Health score: {score}/100")
    fixes = [r for r in results if r.get("status") in ("warning", "missing", "error")]
    if fixes:
        print("  Fix first:")
        for r in fixes:
            print(f"   - {r.get('check')}: {r.get('message', '')}")
    else:
        print("  Nothing urgent. Nice.")
    print("  Note: tests were detected, not executed. Nothing was changed.")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
