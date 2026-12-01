#!/usr/bin/env python3
"""Evaluate a findings bundle against hub quality-gate policy.

Modes (config/quality-gate.yml → mode):
  advisory  — report only; GitHub check always green (org-wide default)
  soft_fail — fail the check on fail_if violations (teams can override required check)
  hard_fail — fail the check on fail_if; warn_if also blocks (post-parity only)
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


def _strip_comment(line: str) -> str:
    if "#" in line:
        return line.split("#", 1)[0].rstrip()
    return line.rstrip()


def _default_cfg() -> Dict[str, Any]:
    return {
        "mode": "advisory",
        "profile": "advisory",
        "package": "default",
        "min_new_lines_for_coverage_dup": 20,
        "fail_severities": ["error"],
        "fail_on_secrets": True,
        "warn_duplication": True,
        "duplication_pct_threshold": 3.0,
        "warn_coverage": True,
        "coverage_threshold": 80.0,
        "complexity_threshold": 15,
        "warn_complexity": True,
    }


def load_gate_config(gate_yml: Path) -> Dict[str, Any]:
    """Load resolved gate-policy.json when present, else parse quality-gate.yml."""
    cfg = _default_cfg()

    # Prefer pre-resolved policy (profiles + app .agentic-quality-gate.yml)
    policy_path = Path(os.environ.get("AGENTIC_TMP") or "") / "gate-policy.json"
    if policy_path.is_file():
        try:
            data = json.loads(policy_path.read_text(encoding="utf-8"))
            for k in cfg:
                if k in data and data[k] is not None:
                    cfg[k] = data[k]
            if "fail_severities" in data and isinstance(data["fail_severities"], list):
                cfg["fail_severities"] = data["fail_severities"]
        except (OSError, json.JSONDecodeError):
            pass
    elif gate_yml.is_file():
        section: Optional[str] = None
        for raw in gate_yml.read_text(encoding="utf-8").splitlines():
            line = _strip_comment(raw)
            if not line.strip():
                continue
            if re.match(r"^mode:\s*", line):
                cfg["mode"] = line.split(":", 1)[1].strip().strip("\"'")
                continue
            if "min_new_lines_for_coverage_dup:" in line:
                try:
                    cfg["min_new_lines_for_coverage_dup"] = int(
                        line.split(":", 1)[1].strip()
                    )
                except ValueError:
                    pass
                continue
            if line.strip() == "fail_if:":
                section = "fail_if"
                continue
            if line.strip() == "warn_if:":
                section = "warn_if"
                continue
            if section == "fail_if":
                if "new_secrets:" in line:
                    cfg["fail_on_secrets"] = "true" in line.lower()
                m = re.search(r"new_findings_severity:\s*\[([^\]]*)\]", line)
                if m:
                    cfg["fail_severities"] = [
                        s.strip().strip("\"'")
                        for s in m.group(1).split(",")
                        if s.strip()
                    ]
            if section == "warn_if":
                if "new_duplication_pct" in line or "new_duplication_blocks" in line:
                    cfg["warn_duplication"] = True
                    m = re.search(r">\s*(\d+(?:\.\d+)?)", line)
                    if m and "duplication_pct" in line:
                        cfg["duplication_pct_threshold"] = float(m.group(1))
                if "changed_file_coverage_pct" in line:
                    cfg["warn_coverage"] = True
                    m = re.search(r"<\s*(\d+(?:\.\d+)?)", line)
                    if m:
                        cfg["coverage_threshold"] = float(m.group(1))
                if "complexity_increase" in line or "complexity" in line:
                    cfg["warn_complexity"] = True
                    m = re.search(r">\s*(\d+)", line)
                    if m:
                        cfg["complexity_threshold"] = int(m.group(1))

    env_dup = (os.environ.get("JSCPD_MAX_PCT_NEW_CODE") or "").strip()
    if env_dup:
        try:
            cfg["duplication_pct_threshold"] = float(env_dup)
        except ValueError:
            pass
    # Env override for gradual rollout without editing hub YAML per caller
    env_mode = (os.environ.get("AGENTIC_GATE_MODE") or "").strip()
    if env_mode in {"advisory", "soft_fail", "hard_fail"}:
        cfg["mode"] = env_mode
    return cfg


def evaluate(
    findings: List[Dict[str, Any]], cfg: Dict[str, Any], new_lines: int
) -> Dict[str, Any]:
    mode = cfg["mode"]
    min_lines = int(cfg["min_new_lines_for_coverage_dup"])
    apply_dup_cov = new_lines >= min_lines

    in_diff = [f for f in findings if f.get("in_pr_diff")]
    # Secrets: count any (even outside PR hunk) — leaked creds must not merge
    secrets_in_diff = [f for f in findings if f.get("category") == "secret"]
    # Sonar-style security hotspots (eval / XSS / cmd injection / weak crypto / …)
    security_hotspots = [f for f in in_diff if f.get("category") == "security"]
    # Other error-severity bugs (exclude metrics categories + security/secrets)
    metric_cats = {
        "secret",
        "security",
        "complexity",
        "duplication",
        "coverage",
    }
    errors_in_diff = [
        f
        for f in in_diff
        if f.get("severity") in (cfg.get("fail_severities") or ["error"])
        and f.get("category") not in metric_cats
        and f.get("category") != "tooling"
    ]
    dup_blocks = [
        f
        for f in in_diff
        if f.get("category") == "duplication" and f.get("rule_id") == "duplication"
    ]
    dup_density_finding = next(
        (f for f in in_diff if f.get("rule_id") == "duplication_density"),
        None,
    )
    dup_over_threshold = bool(
        dup_density_finding and (dup_density_finding.get("raw") or {}).get("over_threshold")
    )
    dup_findings = dup_blocks  # line-comment blocks; gate primary is density %
    cov_findings = [
        f
        for f in in_diff
        if f.get("category") == "coverage" and f.get("severity") != "info"
    ]
    cov_overall = next(
        (f for f in findings if f.get("rule_id") == "new_code_coverage_overall"),
        None,
    )
    cov_raw = (cov_overall or {}).get("raw") or {}
    cov_unmeasured = [
        f for f in cov_findings if f.get("rule_id") == "coverage_file_unmeasured"
    ]
    # Missing coverage report is info — warn only when hard_fail wants evidence
    cov_missing = [
        f
        for f in findings
        if f.get("engine") == "coverage" and f.get("rule_id") == "coverage_report_missing"
    ]
    complexity = [f for f in in_diff if f.get("category") == "complexity"]
    warnings_other = [
        f
        for f in in_diff
        if f.get("severity") == "warning"
        and f.get("category")
        not in {"duplication", "coverage", "complexity", "secret", "security"}
    ]

    fail_reasons: List[str] = []
    warn_reasons: List[str] = []

    tooling = [f for f in findings if f.get("category") == "tooling"]
    if tooling:
        fail_reasons.append(
            f"{len(tooling)} scanner(s) failed to run (fail-closed)"
        )
    if cfg.get("fail_on_secrets") and secrets_in_diff:
        fail_reasons.append(f"{len(secrets_in_diff)} secret finding(s)")
    if security_hotspots:
        fail_reasons.append(
            f"{len(security_hotspots)} security hotspot(s) in PR diff"
        )
    if errors_in_diff:
        fail_reasons.append(
            f"{len(errors_in_diff)} error-severity finding(s) in PR diff"
        )

    if apply_dup_cov:
        if cfg.get("warn_duplication") and dup_over_threshold and dup_density_finding:
            raw = dup_density_finding.get("raw") or {}
            warn_reasons.append(
                f"duplication on new code {raw.get('duplication_pct')}% "
                f"(required ≤ {cfg.get('duplication_pct_threshold', 3)}%)"
            )
        elif cfg.get("warn_duplication") and dup_findings and not dup_density_finding:
            # Legacy fallback when density finding missing
            warn_reasons.append(
                f"{len(dup_findings)} duplication block(s) touching the PR"
            )
        if cfg.get("warn_coverage") and cov_raw.get("under"):
            stale = " (report older than changes)" if cov_raw.get("stale_report") else ""
            warn_reasons.append(
                f"coverage on new code {cov_raw.get('pct')}% "
                f"({cov_raw.get('covered')}/{cov_raw.get('coverable')} lines; "
                f"required ≥ {cfg.get('coverage_threshold')}%){stale}"
            )
            if cov_unmeasured:
                warn_reasons.append(
                    f"{len(cov_unmeasured)} changed file(s) missing from coverage report"
                )
        elif cfg.get("warn_coverage") and cov_unmeasured and not cov_raw:
            warn_reasons.append(
                f"{len(cov_unmeasured)} changed file(s) missing from coverage report"
            )
        elif cfg.get("warn_coverage") and cov_findings and not cov_raw.get("under"):
            if cov_unmeasured:
                warn_reasons.append(
                    f"{len(cov_unmeasured)} changed file(s) missing from coverage report"
                )
            elif not cov_overall:
                warn_reasons.append(
                    f"{len(cov_findings)} changed-file coverage finding(s) "
                    f"(threshold {cfg.get('coverage_threshold')}%)"
                )
        elif cfg.get("warn_coverage") and cov_missing and mode == "hard_fail":
            warn_reasons.append(
                "coverage report missing (required for hard_fail on large PRs)"
            )
        if cfg.get("warn_complexity") and complexity:
            warn_reasons.append(
                f"{len(complexity)} function(s) over complexity "
                f"{cfg.get('complexity_threshold')}"
            )
    else:
        if dup_findings or cov_findings or complexity:
            warn_reasons.append(
                f"skipped coverage/duplication/complexity gates "
                f"(new_lines={new_lines} < {min_lines})"
            )

    if warnings_other:
        warn_reasons.append(f"{len(warnings_other)} other warning(s) in PR diff")

    # Status from policy
    status = "pass"
    if fail_reasons:
        status = "fail"
    elif warn_reasons and not (
        len(warn_reasons) == 1 and warn_reasons[0].startswith("skipped")
    ):
        status = "warn"
    elif warn_reasons and warn_reasons[0].startswith("skipped"):
        # Tiny PR skip note alone → still pass
        status = "pass"

    # Blocking policy
    blocking = False
    exit_code = 0
    if mode == "soft_fail":
        blocking = status == "fail"
        exit_code = 1 if blocking else 0
    elif mode == "hard_fail":
        # warn_if becomes blocking under hard_fail
        if status == "warn":
            status = "fail"
            fail_reasons = fail_reasons + [
                f"[hard_fail] {r}" for r in warn_reasons if not r.startswith("skipped")
            ]
            warn_reasons = [r for r in warn_reasons if r.startswith("skipped")]
        blocking = status == "fail"
        exit_code = 1 if blocking else 0
    else:
        # advisory
        blocking = False
        exit_code = 0

    # Scanner infra failures always fail the job (even advisory) — empty scan ≠ clean PR
    if tooling:
        status = "fail"
        blocking = True
        exit_code = 1

    notes = {
        "advisory": "Advisory mode: GitHub check stays green. Flip to soft_fail after pilot.",
        "soft_fail": "Soft-fail: check fails on fail_if (secrets/errors). Teams may mark check non-required.",
        "hard_fail": "Hard-fail: fail_if and warn_if both block. Enable only when the org is ready.",
    }

    return {
        "mode": mode,
        "status": status,
        "blocking": blocking,
        "exit_code": exit_code,
        "new_lines": new_lines,
        "min_new_lines_for_coverage_dup": min_lines,
        "coverage_dup_gates_applied": apply_dup_cov,
        "counts": {
            "findings_total": len(findings),
            "in_pr_diff": len(in_diff),
            "errors_in_diff": len(errors_in_diff),
            "warnings_in_diff": sum(1 for f in in_diff if f.get("severity") == "warning"),
            "secrets": len(secrets_in_diff),
            "security_hotspots": len(security_hotspots),
            "scanner_failures": len(tooling),
            "duplication": len(dup_blocks),
            "duplication_pct": (dup_density_finding or {}).get("raw", {}).get(
                "duplication_pct"
            ),
            "coverage": len(cov_findings),
            "coverage_pct": cov_raw.get("pct"),
            "coverage_unmeasured_files": len(cov_unmeasured),
            "complexity": len(complexity),
        },
        "fail_reasons": fail_reasons,
        "warn_reasons": warn_reasons,
        "note": notes.get(mode, notes["advisory"]),
        "engines": sorted({f.get("engine") for f in findings if f.get("engine")}),
    }


def _condition_lines(result: Dict[str, Any], findings: List[Dict[str, Any]]) -> List[str]:
    """Sonar-style failed/warning conditions with thresholds."""
    out: List[str] = []
    c = result["counts"]
    status = result["status"]
    mark_fail = "❌" if status == "fail" else "⚠️"

    if c.get("scanner_failures", 0) > 0:
        out.append(
            f"- {mark_fail} **{c['scanner_failures']}** scanner(s) failed to run "
            f"(required = all scanners healthy)"
        )
    if c.get("security_hotspots", 0) > 0:
        out.append(
            f"- {mark_fail} **{c['security_hotspots']}** Security Hotspot(s) "
            f"(required = **0**)"
        )
    if c.get("secrets", 0) > 0:
        out.append(
            f"- {mark_fail} **{c['secrets']}** secret(s) in changed code "
            f"(required = **0**)"
        )
    if c.get("errors_in_diff", 0) > 0:
        out.append(
            f"- {mark_fail} **{c['errors_in_diff']}** new error-severity issue(s) "
            f"(required = **0**)"
        )
    if c.get("complexity", 0) > 0:
        for f in findings:
            if f.get("category") != "complexity" or not f.get("in_pr_diff"):
                continue
            raw = f.get("raw") or {}
            ccn = raw.get("ccn")
            thr = raw.get("threshold", 15)
            func = raw.get("function") or "function"
            loc = f.get("path") or "—"
            if f.get("start_line"):
                loc = f"{loc}:{f['start_line']}"
            if ccn is not None:
                out.append(
                    f"- {mark_fail} Complexity on `{loc}` — `{func}` is **{ccn}** "
                    f"(required ≤ **{thr}**)"
                )
            else:
                out.append(f"- {mark_fail} {f.get('message')}")
    dens = next(
        (f for f in findings if f.get("rule_id") == "duplication_density"),
        None,
    )
    if dens and (dens.get("raw") or {}).get("over_threshold"):
        raw = dens.get("raw") or {}
        out.append(
            f"- {mark_fail} Duplication on New Code **{raw.get('duplication_pct')}%** "
            f"(required ≤ **{raw.get('threshold_pct', 3)}%**)"
        )
    elif c.get("duplication", 0) > 0 and not dens:
        out.append(
            f"- {mark_fail} **{c['duplication']}** duplication block(s) on new code "
            f"(required ≤ **0**)"
        )
    if c.get("coverage", 0) > 0 or any(
        f.get("category") == "coverage" and f.get("rule_id") == "coverage_report_missing"
        for f in findings
    ):
        missing = any(
            f.get("rule_id") == "coverage_report_missing" for f in findings
        )
        if missing:
            pass  # shown under Metrics (not a failed condition)
        else:
            ov = next(
                (f for f in findings if f.get("rule_id") == "new_code_coverage_overall"),
                None,
            )
            raw = (ov or {}).get("raw") or {}
            if raw.get("under"):
                stale = " — report older than your changes" if raw.get("stale_report") else ""
                out.append(
                    f"- ⚠️ Coverage on New Code **{raw.get('pct')}%** "
                    f"({raw.get('covered')}/{raw.get('coverable')} lines; "
                    f"required ≥ **{raw.get('threshold', 80):.0f}%**){stale}"
                )
            n_un = c.get("coverage_unmeasured_files", 0)
            if n_un:
                out.append(
                    f"- ⚠️ **{n_un}** changed file(s) not in the coverage report "
                    f"(untested or excluded from collection)"
                )
            if not raw.get("under") and not n_un:
                out.append(
                    f"- ⚠️ Coverage findings on changed files: **{c.get('coverage', 0)}** "
                    f"(required ≥ **80%**)"
                )
    # Fall back to gate reasons if nothing structured matched
    if not out:
        for r in result.get("fail_reasons") or []:
            out.append(f"- {mark_fail} {r}")
        for r in result.get("warn_reasons") or []:
            out.append(f"- ⚠️ {r}")
    return out


def render_md(result: Dict[str, Any], findings: List[Dict[str, Any]]) -> str:
    """Compact PR summary — details live on line comments only."""
    status = result["status"]
    mode = result["mode"]
    blocking = result["blocking"]
    emoji = {"pass": "✅", "warn": "⚠️", "fail": "❌"}.get(status, "ℹ️")
    title = "Quality gate"
    if mode == "advisory":
        title += " (advisory)"
    elif mode == "soft_fail":
        title += " (soft-fail)"
    else:
        title += " (hard-fail)"

    lines = [
        f"### {emoji} {title}",
        "",
        f"**Status:** `{status}` · **Mode:** `{mode}` · **Blocking:** `{'yes' if blocking else 'no'}`",
        "",
    ]

    conditions = _condition_lines(result, findings)
    if conditions and status != "pass":
        lines.append("#### Failed conditions")
        lines.append("")
        lines.extend(conditions)
        lines.append("")
    elif status == "pass":
        lines.append("_All quality-gate conditions passed for this PR._")
        lines.append("")

    metrics = _metric_lines(findings)
    if metrics:
        lines.append("#### Metrics")
        lines.append("")
        lines.extend(metrics)
        lines.append("")

    return "\n".join(lines) + "\n"


def _metric_lines(findings: List[Dict[str, Any]]) -> List[str]:
    """Always-visible coverage-on-new-code status (even when the gate passes)."""
    ov = next(
        (f for f in findings if f.get("rule_id") == "new_code_coverage_overall"), None
    )
    if ov:
        raw = ov.get("raw") or {}
        if raw.get("under"):
            return []  # already listed under conditions
        stale = " — ⚠️ report older than your changes" if raw.get("stale_report") else ""
        return [
            f"- ✅ Coverage on New Code **{raw.get('pct')}%** "
            f"({raw.get('covered')}/{raw.get('coverable')} lines; "
            f"required ≥ **{raw.get('threshold', 80):.0f}%**){stale}"
        ]
    if any(f.get("rule_id") == "coverage_report_missing" for f in findings):
        return [
            "- ℹ️ Coverage on New Code **not measured** — no coverage report found. "
            "Re-run with coverage (`local-gate.sh --coverage`, or `coverage: auto` in run-qg), "
            "or run your tests with lcov/Cobertura/JaCoCo output first."
        ]
    return []


def main() -> int:
    if len(sys.argv) != 6:
        print(
            "usage: evaluate-gate.py <findings.json> <quality-gate.yml> "
            "<gate-result.json> <quality-gate.md> <new_lines>",
            file=sys.stderr,
        )
        return 2
    bundle_path, gate_yml, gate_out, gate_md, new_lines_s = sys.argv[1:6]
    new_lines = int(new_lines_s or 0)
    bundle = json.loads(Path(bundle_path).read_text(encoding="utf-8"))
    findings = bundle.get("findings") or []
    cfg = load_gate_config(Path(gate_yml))
    result = evaluate(findings, cfg, new_lines)
    Path(gate_out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    Path(gate_md).write_text(render_md(result, findings), encoding="utf-8")
    print(
        f"  Gate status={result['status']} mode={result['mode']} "
        f"blocking={result['blocking']} exit={result['exit_code']}"
    )
    # Script always returns 0; apply-quality-gate.sh reads exit_code for soft/hard
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
