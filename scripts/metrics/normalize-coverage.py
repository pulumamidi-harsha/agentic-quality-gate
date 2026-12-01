#!/usr/bin/env python3
"""Coverage on New Code (Sonar-style) from imported reports + changed lines.

new_code_coverage = covered new lines / coverable new lines

* "new lines" come from pr-changed-lines.json (git diff -U0)
* "coverable" = lines the coverage report knows about (comments/blank/non-exec
  lines are absent from reports, exactly like Sonar)
* formats: lcov, Istanbul coverage-final.json, Cobertura, JaCoCo, Go cover profile
"""
from __future__ import annotations

import fnmatch
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

sys.path.insert(0, str(Path(__file__).resolve().parent))
import coverage_lib as cl  # noqa: E402

CODE_EXT = {
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".py", ".go", ".java", ".kt",
    ".rb", ".php", ".cs", ".rs", ".scala",
}

# Files that are not meaningfully unit-testable / are test code themselves.
DEFAULT_EXCLUDE = [
    "*.spec.*", "*.test.*", "*.e2e-spec.*", "*_test.go", "*Test.java", "*Tests.java",
    "*Test.kt", "*Tests.cs", "test_*.py", "*_test.py", "conftest.py", "__init__.py", "*/__init__.py", "*.d.ts",
    "*.config.*", "*.stories.*", "*.mock.*", "*.generated.*", "*_pb2.py",
    "*/test/*", "*/tests/*", "*/__tests__/*", "*/__mocks__/*", "*/fixtures/*",
    "*/migrations/*", "test/*", "tests/*",
]


def load_changed(path: Path) -> List[str]:
    if not path.is_file():
        return []
    return [cl.norm_path(ln) for ln in path.read_text().splitlines() if ln.strip()]


def excluded(path: str, extra: List[str]) -> bool:
    p = cl.norm_path(path)
    return any(fnmatch.fnmatch(p, pat) for pat in DEFAULT_EXCLUDE + extra)


def expand(ranges: List[List[int]]) -> Set[int]:
    out: Set[int] = set()
    for s, e in ranges:
        out.update(range(int(s), int(e) + 1))
    return out


def finding(
    rule_id: str,
    severity: str,
    message: str,
    remediation: str,
    *,
    path: Optional[str] = None,
    start: Optional[int] = None,
    end: Optional[int] = None,
    fingerprint: str,
    raw: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "engine": "coverage",
        "rule_id": rule_id,
        "severity": severity,
        "category": "coverage",
        "path": path,
        "start_line": start,
        "end_line": end,
        "message": message,
        "remediation": remediation,
        "in_pr_diff": True,
        "fingerprint": fingerprint,
        "raw": raw,
    }


MISSING_HINT = (
    "`run-qg` runs your unit tests when it can (test:cov, Jest, pytest-cov, "
    "JaCoCo, Go cover). Install dependencies first, or set `coverage_command` "
    "in .agentic-quality-gate.yml. In CI the AI-review job publishes the "
    "`agentic-coverage` artifact."
)


def main() -> int:
    if len(sys.argv) < 5:
        print(
            "usage: normalize-coverage.py <changed.txt> <out.json> <threshold> "
            "<agentic_tmp> [workdir]",
            file=sys.stderr,
        )
        return 2
    changed_path = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    threshold = float(sys.argv[3])
    tmp = Path(sys.argv[4])
    work = Path(sys.argv[5]) if len(sys.argv) > 5 else Path.cwd()

    extra_exclude = [
        s.strip() for s in os.environ.get("COVERAGE_EXCLUDE", "").split(",") if s.strip()
    ]
    min_unmeasured = int(os.environ.get("COVERAGE_UNMEASURED_MIN_LINES", "5"))

    changed = load_changed(changed_path)
    code_files = [
        c for c in changed
        if Path(c).suffix.lower() in CODE_EXT and not excluded(c, extra_exclude)
    ]
    if not code_files:
        out_path.write_text("[]\n", encoding="utf-8")
        print("  No testable PR code files for coverage — skip")
        return 0

    lines_path = tmp / "pr-changed-lines.json"
    changed_lines: Optional[Dict[str, List[List[int]]]] = None
    if lines_path.is_file():
        try:
            changed_lines = json.loads(lines_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            changed_lines = None

    run_status: Dict[str, Any] = {}
    run_path = tmp / "coverage-run.json"
    if run_path.is_file():
        try:
            run_status = json.loads(run_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            run_status = {}

    disc = cl.discover([tmp, work], work)
    cov = disc.merged()

    if not cov:
        why = run_status.get("reason") or ""
        msg = "No coverage report found (lcov / Istanbul / Cobertura / JaCoCo / Go cover)."
        if run_status.get("ran"):
            msg += f" Tests were run (`{run_status.get('command')}`, exit {run_status.get('exit_code')}) but wrote no report."
        elif why:
            msg += f" Could not run tests automatically: {why}."
        out_path.write_text(
            json.dumps(
                [
                    finding(
                        "coverage_report_missing",
                        "info",
                        msg,
                        MISSING_HINT,
                        fingerprint="coverage:missing",
                    )
                ],
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print("  Coverage report missing — info finding emitted")
        return 0

    stale = False
    if not run_status.get("ran"):
        newest_src = 0.0
        for c in code_files:
            try:
                newest_src = max(newest_src, (work / c).stat().st_mtime)
            except OSError:
                continue
        stale = disc.newest_mtime + 1.0 < newest_src

    findings: List[Dict[str, Any]] = []
    covered_total = coverable_total = 0
    measured: List[str] = []
    unmeasured: List[str] = []
    per_file: List[Dict[str, Any]] = []

    for cf in code_files:
        new_lines: Optional[Set[int]] = None
        if changed_lines is not None and cf in changed_lines:
            new_lines = expand(changed_lines[cf])
        m = cl.match_file(cf, cov)
        if not m:
            n = len(new_lines) if new_lines is not None else 0
            if n == 0 or n >= min_unmeasured:
                unmeasured.append(cf)
                findings.append(
                    finding(
                        "coverage_file_unmeasured",
                        "warning",
                        f"{cf} is not in any coverage report ({n or 'all'} changed line(s) "
                        "unmeasured). It is likely untested or excluded from collection.",
                        "Add tests that import this file, or include it in your coverage "
                        "collection config (e.g. Jest `collectCoverageFrom`).",
                        path=cf,
                        start=1,
                        fingerprint=f"coverage:unmeasured:{cf}",
                        raw={"changed_lines": n},
                    )
                )
            continue
        _, lmap = m
        pool = new_lines if new_lines is not None else set(lmap)
        coverable = sorted(ln for ln in pool if ln in lmap)
        if not coverable:
            continue  # only comments / blank / non-executable lines changed
        uncovered = [ln for ln in coverable if lmap[ln] <= 0]
        covered = len(coverable) - len(uncovered)
        covered_total += covered
        coverable_total += len(coverable)
        measured.append(cf)
        pct = 100.0 * covered / len(coverable)
        per_file.append(
            {
                "path": cf,
                "pct": round(pct, 1),
                "covered": covered,
                "coverable": len(coverable),
                "uncovered_ranges": cl.compress_ranges(uncovered) if uncovered else [],
            }
        )
        if uncovered and pct + 1e-6 < threshold:
            ranges = cl.compress_ranges(uncovered)
            findings.append(
                finding(
                    "new_code_coverage",
                    "warning",
                    f"{pct:.1f}% of new lines covered ({covered}/{len(coverable)}); "
                    f"uncovered lines: {cl.format_ranges(ranges)}.",
                    "Add unit tests that execute the uncovered new lines.",
                    path=cf,
                    start=ranges[0][0],
                    end=ranges[0][1],
                    fingerprint=f"coverage:file:{cf}:{pct:.1f}",
                    raw={
                        "pct": round(pct, 1),
                        "covered": covered,
                        "coverable": len(coverable),
                        "uncovered_ranges": ranges,
                    },
                )
            )

    overall_pct: Optional[float] = None
    if coverable_total:
        overall_pct = 100.0 * covered_total / coverable_total
        under = overall_pct + 1e-6 < threshold
        if not under:
            # Gate is on overall new-code coverage (Sonar parity); keep per-file
            # detail as hints only.
            for f in findings:
                if f["rule_id"] == "new_code_coverage":
                    f["severity"] = "info"
        reports = [{"file": str(r.path.relative_to(work)) if str(r.path).startswith(str(work)) else str(r.path),
                    "format": r.fmt} for r in disc.reports]
        findings.append(
            finding(
                "new_code_coverage_overall",
                "warning" if under else "info",
                f"Coverage on new code {overall_pct:.1f}% "
                f"({covered_total}/{coverable_total} lines; required ≥ {threshold:.0f}%)"
                + (" — report is older than your changes; re-run tests" if stale else ""),
                "Cover the uncovered new lines listed per file.",
                fingerprint="coverage:overall",
                raw={
                    "under": under,
                    "pct": round(overall_pct, 1),
                    "covered": covered_total,
                    "coverable": coverable_total,
                    "threshold": threshold,
                    "files_measured": len(measured),
                    "files_unmeasured": unmeasured,
                    "stale_report": stale,
                    "reports": reports,
                    "tests": run_status or None,
                },
            )
        )

    summary = {
        "new_code_coverage_pct": None if overall_pct is None else round(overall_pct, 1),
        "covered": covered_total,
        "coverable": coverable_total,
        "threshold": threshold,
        "files": per_file,
        "unmeasured": unmeasured,
        "stale_report": stale,
        "reports": [{"file": str(r.path), "format": r.fmt} for r in disc.reports],
    }
    (tmp / "coverage-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    out_path.write_text(json.dumps(findings, indent=2) + "\n", encoding="utf-8")

    fmts = ",".join(sorted({r.fmt for r in disc.reports}))
    if overall_pct is None:
        print(f"  Coverage: reports ({fmts}) loaded · no coverable new lines in changed files")
    else:
        print(
            f"  Coverage on new code: {overall_pct:.1f}% ({covered_total}/{coverable_total} lines) · "
            f"reports: {fmts} · unmeasured files: {len(unmeasured)}"
            + (" · STALE report" if stale else "")
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
