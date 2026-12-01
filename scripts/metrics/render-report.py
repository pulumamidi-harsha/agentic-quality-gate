#!/usr/bin/env python3
"""Render the local quality-gate run as one self-contained HTML report.

The report is written OUTSIDE the application repo (default
~/.cache/agentic-quality-gate/reports/<repo>-<hash>/latest.html) so it can
never be committed by accident. Every run overwrites latest.html and keeps the
last few runs under history/.

Safety notes:
  * All scan data is embedded as JSON; the template builds the page with
    textContent only, and a CSP meta tag pins the script and style by hash.
  * Code snippets are read only from files inside the repo root, and are
    withheld for anything that looks like a secret.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = 1
MAX_FINDINGS = 500
SNIPPET_CONTEXT = 2
SNIPPET_MAX_HIGHLIGHT = 12
MAX_LINE_CHARS = 240
MAX_FILE_BYTES = 2_000_000
KEEP_HISTORY_FILES = 10
HISTORY_ROWS = 15
SECRET_RULE_RE = re.compile(
    r"secret|credential|passw(or)?d|passwd|token|api[-_]?key|private[-_]?key|aws[-_]?key",
    re.IGNORECASE,
)
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
TEMPLATE_REL = Path("templates") / "report.html"


def load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _git(repo: Path, *args: str) -> Optional[str]:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = out.stdout.strip()
    return text if out.returncode == 0 and text else None


def report_dir(repo_root: Path, override: Optional[str] = None) -> Path:
    """Per-repo report folder under the user cache (never inside the repo)."""
    base = Path(
        override
        or os.environ.get("AGENTIC_REPORT_DIR")
        or (Path.home() / ".cache" / "agentic-quality-gate" / "reports")
    )
    root = repo_root.resolve()
    slug_name = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-") or "repo"
    digest = hashlib.sha1(str(root).encode("utf-8")).hexdigest()[:8]
    return base / f"{slug_name}-{digest}"


def read_repo_lines(repo_root: Path, rel: str) -> Optional[List[str]]:
    """Read a file only if it resolves to a regular file inside the repo."""
    if not rel or rel.startswith("/") or "\x00" in rel:
        return None
    root = repo_root.resolve()
    try:
        target = (root / rel).resolve()
        target.relative_to(root)
    except (ValueError, OSError):
        return None
    try:
        if not target.is_file() or target.stat().st_size > MAX_FILE_BYTES:
            return None
        return target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None


def looks_like_secret(f: Dict[str, Any]) -> bool:
    if f.get("category") == "secret":
        return True
    return bool(SECRET_RULE_RE.search(str(f.get("rule_id") or "")))


def build_snippet(repo_root: Path, f: Dict[str, Any]) -> Dict[str, Any]:
    """Return {'snippet': ..., 'snippet_hidden': bool} for a finding."""
    path, start = f.get("path"), f.get("start_line")
    if not path or not start:
        return {"snippet": None, "snippet_hidden": False}
    if looks_like_secret(f):
        return {"snippet": None, "snippet_hidden": True}
    lines = read_repo_lines(repo_root, str(path))
    if lines is None:
        return {"snippet": None, "snippet_hidden": False}
    start = max(1, int(start))
    end = int(f.get("end_line") or start)
    end = max(start, min(end, start + SNIPPET_MAX_HIGHLIGHT - 1))
    first = max(1, start - SNIPPET_CONTEXT)
    last = min(len(lines), end + SNIPPET_CONTEXT)
    if first > len(lines):
        return {"snippet": None, "snippet_hidden": False}
    chunk = [ln[:MAX_LINE_CHARS] for ln in lines[first - 1 : last]]
    return {"snippet": {"start": first, "lines": chunk, "hl": [start, end]}, "snippet_hidden": False}


def parse_lizard(path: Path, limit: int = 8) -> Dict[str, Any]:
    """Top functions by cyclomatic complexity from Lizard's CSV output."""
    rows: List[Dict[str, Any]] = []
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            for row in csv.reader(io.StringIO(text)):
                if len(row) < 10:
                    continue
                try:
                    ccn = int(row[1])
                    start = int(row[9])
                except ValueError:
                    continue
                rows.append(
                    {
                        "ccn": ccn,
                        "file": row[6].strip().lstrip("./"),
                        "function": row[7].strip(),
                        "start": start,
                    }
                )
        except OSError:
            rows = []
    rows.sort(key=lambda r: -r["ccn"])
    return {"measured": bool(rows), "max": rows[0]["ccn"] if rows else None, "top": rows[:limit]}


def history_rows(repo_root: Path) -> List[Dict[str, Any]]:
    metrics_dir = Path(
        os.environ.get("AGENTIC_METRICS_DIR")
        or (Path.home() / ".cache" / "agentic-quality-gate" / "metrics")
    )
    path = metrics_dir / "history.jsonl"
    if not path.is_file():
        return []
    want = str(repo_root.resolve())
    out: List[Dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for ln in lines:
        try:
            r = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if r.get("repo") != want:
            continue
        findings = r.get("findings") or {}
        out.append(
            {
                "ts": int(r.get("ts") or 0),
                "status": r.get("status") or "na",
                "issues": int(findings.get("finding_count") or 0),
                "coverage": r.get("new_code_coverage_pct"),
            }
        )
    return out[-HISTORY_ROWS:]


def _fmt_num(v: Optional[float]) -> str:
    if v is None:
        return "n/a"
    return f"{v:g}"


def build_conditions(
    gate: Dict[str, Any],
    pkg: Dict[str, Any],
    cov: Dict[str, Any],
    dup: Dict[str, Any],
    cx: Dict[str, Any],
    engines: Dict[str, Any],
) -> List[Dict[str, Any]]:
    counts = gate.get("counts") or {}
    applied = bool(gate.get("coverage_dup_gates_applied", True))
    conds: List[Dict[str, Any]] = []

    def count_cond(cid: str, label: str, value: int, detail: str) -> None:
        conds.append(
            {
                "id": cid,
                "label": label,
                "kind": "count",
                "op": "max",
                "value": value,
                "display": str(value),
                "threshold": 0,
                "threshold_display": "0",
                "state": "fail" if value > 0 else "pass",
                "detail": detail,
            }
        )

    count_cond("security", "Security hotspots", int(counts.get("security_hotspots") or 0), "Must be 0 in changed code.")
    count_cond("secrets", "Hardcoded secrets", int(counts.get("secrets") or 0), "Must be 0. A leaked secret must be rotated, not just deleted.")
    count_cond("errors", "Errors in changed code", int(counts.get("errors_in_diff") or 0), "Must be 0.")

    # Coverage on new code (min)
    cov_thr = float(cov.get("threshold") if cov.get("threshold") is not None else pkg.get("coverage_threshold", 80))
    cov_pct = cov.get("pct")
    if cov_pct is None:
        cov_state, cov_detail = "na", "No coverage was measured. Run your tests with coverage, or add a coverage_command."
    elif not applied:
        cov_state, cov_detail = "info", f"Needs at least {_fmt_num(cov_thr)}%. Not enforced for a change this small."
    else:
        cov_state = "warn" if cov_pct + 1e-6 < cov_thr else "pass"
        cov_detail = f"Needs at least {_fmt_num(cov_thr)}%. {cov.get('covered', 0)} of {cov.get('coverable', 0)} new lines are run by tests."
    conds.append(
        {
            "id": "coverage",
            "label": "Coverage on new code",
            "kind": "ratio",
            "op": "min",
            "value": cov_pct,
            "display": "n/a" if cov_pct is None else f"{_fmt_num(round(cov_pct, 1))}%",
            "threshold": cov_thr,
            "threshold_display": f"{_fmt_num(cov_thr)}%",
            "state": cov_state,
            "detail": cov_detail,
        }
    )

    # Duplication on new code (max)
    dup_thr = float(dup.get("threshold") if dup.get("threshold") is not None else pkg.get("duplication_max_pct", 3))
    dup_pct = dup.get("pct")
    if dup_pct is None:
        dup_state = "na"
        dup_detail = "Duplication was not measured."
    elif not applied:
        dup_state, dup_detail = "info", f"Must be at most {_fmt_num(dup_thr)}%. Not enforced for a change this small."
    else:
        dup_state = "warn" if dup_pct > dup_thr else "pass"
        dup_detail = f"Must be at most {_fmt_num(dup_thr)}% of new lines."
    conds.append(
        {
            "id": "duplication",
            "label": "Duplication on new code",
            "kind": "ratio",
            "op": "max",
            "value": dup_pct,
            "display": "n/a" if dup_pct is None else f"{_fmt_num(dup_pct)}%",
            "threshold": dup_thr,
            "threshold_display": f"{_fmt_num(dup_thr)}%",
            "state": dup_state,
            "detail": dup_detail,
        }
    )

    # Complexity (max)
    cx_thr = float(cx.get("threshold") if cx.get("threshold") is not None else pkg.get("complexity_threshold", 15))
    cx_max = cx.get("max")
    if cx_max is None:
        cx_state, cx_detail = "na", "No functions were measured in the changed files."
    elif not applied:
        cx_state, cx_detail = "info", f"Each function should stay at or under {_fmt_num(cx_thr)}. Not enforced for a change this small."
    else:
        cx_state = "warn" if cx_max > cx_thr else "pass"
        cx_detail = f"Highest complexity of any changed function. Limit is {_fmt_num(cx_thr)}."
    conds.append(
        {
            "id": "complexity",
            "label": "Function complexity",
            "kind": "ratio",
            "op": "max",
            "value": cx_max,
            "display": "n/a" if cx_max is None else str(cx_max),
            "threshold": cx_thr,
            "threshold_display": _fmt_num(cx_thr),
            "state": cx_state,
            "detail": cx_detail,
        }
    )

    failed = [n for n, e in engines.items() if (e or {}).get("status") == "failed"]
    count_cond(
        "scanners",
        "Scanner failures",
        len(failed),
        "Every scanner must run. A scanner that crashed counts as a failure." if not failed else "Failed: " + ", ".join(failed),
    )
    return conds


def build_report_data(
    tmp: Path,
    repo_root: Path,
    *,
    base: str = "main",
    staged: bool = False,
    explicit_files: bool = False,
    hub: Optional[Path] = None,
    out_path: Optional[Path] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    now = now if now is not None else time.time()
    gate = load_json(tmp / "gate-result.json", {})
    bundle = load_json(tmp / "findings.json", {})
    raw_findings = bundle.get("findings") if isinstance(bundle, dict) else bundle
    if not isinstance(raw_findings, list):
        raw_findings = []
    engines_doc = load_json(tmp / "engine-status.json", {})
    engines = engines_doc.get("engines") or {}
    pkg = load_json(tmp / "quality-package.json", {})
    policy = load_json(tmp / "gate-policy.json", {})
    cov_summary = load_json(tmp / "coverage-summary.json", {})
    cov_run = load_json(tmp / "coverage-run.json", {})
    changed_lines = load_json(tmp / "pr-changed-lines.json", {})
    changed_files: List[str] = []
    cf_path = tmp / "pr-changed-files.txt"
    if cf_path.is_file():
        changed_files = [ln.strip() for ln in cf_path.read_text(encoding="utf-8").splitlines() if ln.strip()]

    tooling = [f for f in raw_findings if f.get("category") == "tooling"]
    real = [f for f in raw_findings if f.get("category") != "tooling"]
    real.sort(
        key=lambda f: (
            SEVERITY_ORDER.get(str(f.get("severity")), 3),
            str(f.get("path") or "~"),
            int(f.get("start_line") or 0),
        )
    )
    truncated = max(0, len(real) - MAX_FINDINGS)
    shown = real[:MAX_FINDINGS]

    findings_out: List[Dict[str, Any]] = []
    for f in shown:
        item = {
            "engine": str(f.get("engine") or ""),
            "rule_id": str(f.get("rule_id") or ""),
            "severity": str(f.get("severity") or "info"),
            "category": str(f.get("category") or "other"),
            "path": f.get("path"),
            "start_line": f.get("start_line"),
            "end_line": f.get("end_line"),
            "message": str(f.get("message") or ""),
            "remediation": f.get("remediation"),
            "in_pr_diff": bool(f.get("in_pr_diff")),
        }
        item.update(build_snippet(repo_root, f))
        findings_out.append(item)

    # Coverage block
    overall = next((f for f in raw_findings if f.get("rule_id") == "new_code_coverage_overall"), None)
    oraw = (overall or {}).get("raw") or {}
    cov_files = cov_summary.get("files") or []
    cov_pct = cov_summary.get("new_code_coverage_pct", oraw.get("pct"))
    coverage = {
        "pct": cov_pct,
        "covered": cov_summary.get("covered", oraw.get("covered", 0)),
        "coverable": cov_summary.get("coverable", oraw.get("coverable", 0)),
        "threshold": cov_summary.get("threshold", pkg.get("coverage_threshold", 80)),
        "stale": bool(cov_summary.get("stale_report", oraw.get("stale_report", False))),
        "reports": cov_summary.get("reports") or [],
        "files": cov_files,
        "unmeasured": cov_summary.get("unmeasured") or [],
        "tests": {
            "ran": bool(cov_run.get("ran")),
            "command": cov_run.get("command"),
            "reason": cov_run.get("reason"),
            "seconds": cov_run.get("seconds"),
        }
        if cov_run
        else None,
    }

    # Duplication block
    density = next((f for f in raw_findings if f.get("rule_id") == "duplication_density"), None)
    dup_blocks = [f for f in raw_findings if f.get("category") == "duplication" and f.get("rule_id") == "duplication"]
    jscpd_ok = (engines.get("jscpd") or {}).get("status") == "ok"
    dup_pct = ((density or {}).get("raw") or {}).get("duplication_pct")
    if dup_pct is None and jscpd_ok:
        dup_pct = 0.0
    duplication = {
        "measured": jscpd_ok,
        "pct": dup_pct,
        "threshold": ((density or {}).get("raw") or {}).get("threshold_pct", pkg.get("duplication_max_pct", 3)),
        "blocks": [
            {
                "path": str(b.get("path") or ""),
                "start": b.get("start_line"),
                "end": b.get("end_line"),
                "lines": int(((b.get("raw") or {}).get("lines")) or 0),
                "other": (b.get("raw") or {}).get("other_path"),
            }
            for b in dup_blocks[:20]
        ],
    }

    complexity = parse_lizard(tmp / "lizard-raw.csv")
    complexity["threshold"] = pkg.get("complexity_threshold", 15)

    # Per-file table
    by_file: Dict[str, Dict[str, Any]] = {}
    cov_by_file = {c.get("path"): c for c in cov_files}
    file_names = list(dict.fromkeys(changed_files + [str(p) for p in changed_lines.keys()]))
    for name in file_names:
        ranges = changed_lines.get(name)
        n_lines = sum(max(0, int(b) - int(a) + 1) for a, b in ranges) if isinstance(ranges, list) else None
        by_file[name] = {
            "path": name,
            "new_lines": n_lines,
            "issues": 0,
            "errors": 0,
            "warnings": 0,
            "coverage": None,
            "unmeasured": name in set(coverage["unmeasured"]),
        }
        c = cov_by_file.get(name)
        if c:
            by_file[name]["coverage"] = {k: c.get(k) for k in ("pct", "covered", "coverable")}
    for f in real:
        p = f.get("path")
        if p in by_file:
            row = by_file[p]
            row["issues"] += 1
            if f.get("severity") == "error":
                row["errors"] += 1
            elif f.get("severity") == "warning":
                row["warnings"] += 1
    files_out = sorted(by_file.values(), key=lambda r: (-r["errors"], -r["warnings"], -r["issues"], r["path"]))

    engines_out = [
        {"name": n, "status": (e or {}).get("status", "unknown"), "reason": (e or {}).get("reason", "")}
        for n, e in sorted(engines.items())
    ]
    for t in tooling:
        if not any(e["name"] == t.get("engine") for e in engines_out):
            engines_out.append({"name": str(t.get("engine")), "status": "failed", "reason": str(t.get("message") or "")})

    branch = _git(repo_root, "rev-parse", "--abbrev-ref", "HEAD")
    head = _git(repo_root, "rev-parse", "--short", "HEAD")
    if explicit_files:
        scope = "Selected files"
    elif staged:
        scope = "Staged changes"
    else:
        scope = f"Changes against {base}"
    hub_version = _git(hub, "rev-parse", "--short", "HEAD") if hub else None

    cond_input_cov = {
        "pct": coverage["pct"],
        "covered": coverage["covered"],
        "coverable": coverage["coverable"],
        "threshold": coverage["threshold"],
    }
    conditions = build_conditions(gate, pkg, cond_input_cov, duplication, complexity, engines)

    report_file = out_path or (report_dir(repo_root) / "latest.html")
    return {
        "schema": SCHEMA_VERSION,
        "meta": {
            "repo_name": repo_root.resolve().name,
            "branch": branch,
            "head_sha": head,
            "base": base,
            "scope": scope,
            "profile": policy.get("profile") or gate.get("profile"),
            "mode": gate.get("mode") or policy.get("mode"),
            "generated_ts": int(now),
            "generated_at": datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds"),
            "hub_version": hub_version,
            "report_path": str(report_file),
            "command": "run-qg",
        },
        "gate": {
            "status": gate.get("status") or "na",
            "mode": gate.get("mode"),
            "blocking": bool(gate.get("blocking")),
            "note": gate.get("note"),
            "new_lines": int(gate.get("new_lines") or 0),
            "min_new_lines": int(gate.get("min_new_lines_for_coverage_dup") or 0),
            "fail_reasons": gate.get("fail_reasons") or [],
            "warn_reasons": gate.get("warn_reasons") or [],
        },
        "conditions": conditions,
        "findings": findings_out,
        "findings_truncated": truncated,
        "files": files_out,
        "coverage": coverage,
        "duplication": duplication,
        "complexity": complexity,
        "engines": engines_out,
        "history": history_rows(repo_root),
    }


def _json_for_script(data: Dict[str, Any]) -> str:
    """JSON safe to embed inside <script type=application/json>."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return (
        text.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _csp_hash(text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return "sha256-" + base64.b64encode(digest).decode("ascii")


def render_html(template: str, data: Dict[str, Any]) -> str:
    script = re.search(r'<script id="aqg-app">(.*?)</script>', template, re.DOTALL)
    style = re.search(r'<style id="aqg-style">(.*?)</style>', template, re.DOTALL)
    if not script or not style:
        raise ValueError("template is missing the aqg-app script or aqg-style block")
    html = template.replace("__AQG_SCRIPT_HASH__", _csp_hash(script.group(1)))
    html = html.replace("__AQG_STYLE_HASH__", _csp_hash(style.group(1)))
    marker = "__AQG_DATA__"
    if html.count(marker) != 1:
        raise ValueError("template must contain exactly one __AQG_DATA__ placeholder")
    # Replace via split so the JSON is never interpreted as a regex/format string.
    head, tail = html.split(marker)
    return head + _json_for_script(data) + tail


def write_report(html: str, out_dir: Path, status: str, now: Optional[float] = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(out_dir, 0o700)
    except OSError:
        pass
    latest = out_dir / "latest.html"
    tmp_file = out_dir / ".latest.html.tmp"
    tmp_file.write_text(html, encoding="utf-8")
    try:
        os.chmod(tmp_file, 0o600)
    except OSError:
        pass
    os.replace(tmp_file, latest)

    hist = out_dir / "history"
    hist.mkdir(exist_ok=True)
    stamp = datetime.fromtimestamp(now if now is not None else time.time()).strftime("%Y%m%d-%H%M%S")
    safe_status = re.sub(r"[^a-z]", "", status.lower()) or "na"
    (hist / f"{stamp}-{safe_status}.html").write_text(html, encoding="utf-8")
    old = sorted(hist.glob("*.html"))[:-KEEP_HISTORY_FILES]
    for p in old:
        try:
            p.unlink()
        except OSError:
            pass
    return latest


_MACOS_BROWSER_JXA = (
    'ObjC.import("AppKit");'
    'var u=$.NSWorkspace.sharedWorkspace.URLForApplicationToOpenURL($.NSURL.URLWithString("https://example.com"));'
    'u ? ObjC.unwrap(u.path) : ""'
)


def macos_default_browser_app() -> Optional[str]:
    """Path of the app macOS uses for https links (the user's default browser)."""
    try:
        out = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", _MACOS_BROWSER_JXA],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    app = out.stdout.strip()
    return app if out.returncode == 0 and app.endswith(".app") and Path(app).exists() else None


def open_in_default_browser(report: Path) -> bool:
    """Open the report in the user's default web browser (never in an editor).

    A file:// link clicked inside Cursor or VS Code opens in the editor, so the
    operating system is asked to open the file with the default browser app.
    """
    target = report.resolve()
    if not target.is_file():
        return False
    if sys.platform == "darwin":
        app = macos_default_browser_app()
        if app:
            try:
                if subprocess.run(["open", "-a", app, str(target)], timeout=15, check=False).returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
    try:
        return bool(webbrowser.open(target.as_uri()))
    except webbrowser.Error:
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tmp", help="AGENTIC_TMP directory with gate artifacts")
    ap.add_argument("--repo-root", required=True)
    ap.add_argument("--base", default="main")
    ap.add_argument("--staged", action="store_true")
    ap.add_argument("--files-mode", action="store_true", help="explicit --files run")
    ap.add_argument("--hub", help="hub checkout (for version + template)")
    ap.add_argument("--template")
    ap.add_argument("--out-dir")
    ap.add_argument("--print-uri", action="store_true", help="print the file:// URI of latest.html and exit")
    ap.add_argument("--open", action="store_true", help="open the report in the default browser after writing it")
    ap.add_argument("--open-existing", action="store_true", help="open the last report without re-rendering")
    args = ap.parse_args()

    repo_root = Path(args.repo_root)
    out_dir = report_dir(repo_root, args.out_dir).resolve()
    latest = out_dir / "latest.html"

    if args.print_uri:
        print(latest.as_uri())
        return 0
    if args.open_existing:
        if not latest.is_file():
            print("error: no report yet for this repo. Run run-qg first.", file=sys.stderr)
            return 1
        print(latest.as_uri())
        if not open_in_default_browser(latest):
            print("warning: could not open a browser. Open the link above manually.", file=sys.stderr)
        return 0
    if not args.tmp:
        print("error: --tmp is required to render a report", file=sys.stderr)
        return 2

    hub = Path(args.hub) if args.hub else Path(__file__).resolve().parents[2]
    template_path = Path(args.template) if args.template else hub / TEMPLATE_REL
    if not template_path.is_file():
        print(f"error: report template not found: {template_path}", file=sys.stderr)
        return 1

    data = build_report_data(
        Path(args.tmp),
        repo_root,
        base=args.base,
        staged=args.staged,
        explicit_files=args.files_mode,
        hub=hub,
        out_path=latest,
    )
    html = render_html(template_path.read_text(encoding="utf-8"), data)
    written = write_report(html, out_dir, str(data["gate"]["status"]))
    print(written.as_uri())
    if args.open and not open_in_default_browser(written):
        print("warning: could not open a browser. Open the link above manually.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
