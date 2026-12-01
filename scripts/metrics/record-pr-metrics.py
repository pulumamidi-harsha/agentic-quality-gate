#!/usr/bin/env python3
"""Append a PR / local-gate metrics snapshot for trends (Sonar history lite).

Writes JSONL under ~/.cache/agentic-quality-gate/metrics/history.jsonl
(or AGENTIC_METRICS_DIR). Safe no-op if inputs missing.
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List


def load_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def summarize_findings(findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_cat = Counter(str(f.get("category") or "other") for f in findings)
    by_sev = Counter(str(f.get("severity") or "info") for f in findings)
    return {
        "finding_count": len(findings),
        "by_category": dict(by_cat),
        "by_severity": dict(by_sev),
        "secrets": by_cat.get("secret", 0),
        "security": by_cat.get("security", 0),
        "complexity": by_cat.get("complexity", 0),
        "duplication": by_cat.get("duplication", 0),
    }


def main() -> int:
    if len(sys.argv) < 2:
        print(
            "usage: record-pr-metrics.py <agentic-tmp-dir> [repo-root]",
            file=sys.stderr,
        )
        return 2

    tmp = Path(sys.argv[1])
    repo = Path(sys.argv[2]) if len(sys.argv) > 2 else Path.cwd()

    gate = load_json(tmp / "gate-result.json") or {}
    findings = load_json(tmp / "findings.json") or []
    if not isinstance(findings, list):
        findings = findings.get("findings") or []
    policy = load_json(tmp / "gate-policy.json") or {}
    pkg = load_json(tmp / "quality-package.json") or {}

    metrics_dir = Path(
        os.environ.get("AGENTIC_METRICS_DIR")
        or (Path.home() / ".cache" / "agentic-quality-gate" / "metrics")
    )
    metrics_dir.mkdir(parents=True, exist_ok=True)
    history = metrics_dir / "history.jsonl"

    row = {
        "ts": int(time.time()),
        "repo": str(repo.resolve()),
        "repo_name": repo.resolve().name,
        "sha": (os.environ.get("GITHUB_SHA") or "").strip() or None,
        "pr": (os.environ.get("GITHUB_PR_NUMBER") or os.environ.get("PR_NUMBER") or "").strip()
        or None,
        "profile": policy.get("profile") or gate.get("profile"),
        "mode": gate.get("mode") or policy.get("mode"),
        "package": pkg.get("name") or policy.get("package"),
        "status": gate.get("status"),
        "blocking": gate.get("blocking"),
        "findings": summarize_findings(findings),
        "new_code_coverage_pct": (gate.get("counts") or {}).get("coverage_pct"),
    }

    with history.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, separators=(",", ":")) + "\n")

    # Also drop a latest snapshot for the IDE / weekly rollup
    (metrics_dir / "latest.json").write_text(
        json.dumps(row, indent=2) + "\n", encoding="utf-8"
    )
    print(f"  Metrics recorded → {history}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
