#!/usr/bin/env python3
"""Print a short trend summary from history.jsonl (last N runs)."""
from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path


def main() -> int:
    metrics_dir = Path(
        os.environ.get("AGENTIC_METRICS_DIR")
        or (Path.home() / ".cache" / "agentic-quality-gate" / "metrics")
    )
    history = metrics_dir / "history.jsonl"
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    if not history.is_file():
        print("No metrics history yet. Run a quality gate first.")
        return 0

    rows = []
    for ln in history.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            rows.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    rows = rows[-limit:]
    if not rows:
        print("No metrics history yet.")
        return 0

    statuses = Counter(str(r.get("status")) for r in rows)
    print(f"Last {len(rows)} runs · statuses={dict(statuses)}")
    for r in rows[-5:]:
        f = r.get("findings") or {}
        print(
            f"  {r.get('repo_name')} status={r.get('status')} "
            f"profile={r.get('profile')} mode={r.get('mode')} "
            f"secrets={f.get('secrets', 0)} security={f.get('security', 0)} "
            f"complexity={f.get('complexity', 0)} dup={f.get('duplication', 0)} "
            f"new_code_cov={r.get('new_code_coverage_pct', 'n/a')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
