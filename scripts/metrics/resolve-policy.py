#!/usr/bin/env python3
"""Resolve hub quality-gate.yml + profile + app override → gate policy JSON.

Precedence (later wins):
  1. Hub config/quality-gate.yml
  2. Hub config/profiles/<profile>.yml
  3. App .agentic-quality-gate.yml (repo root)
  4. Env AGENTIC_GATE_MODE / AGENTIC_GATE_PROFILE / AGENTIC_GATE_PACKAGE

App file example:
  profile: legacy-tolerant
  package: java
  mode: advisory
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


def _strip(line: str) -> str:
    return line.split("#", 1)[0].rstrip() if "#" in line else line.rstrip()


def parse_gate_like(text: str) -> Dict[str, Any]:
    """Parse quality-gate / profile / app override YAML subset."""
    cfg: Dict[str, Any] = {}
    section: Optional[str] = None  # fail_if | warn_if

    for raw in text.splitlines():
        line = _strip(raw)
        stripped = line.strip()
        if not stripped:
            continue

        if re.match(r"^mode:\s*", line):
            cfg["mode"] = line.split(":", 1)[1].strip().strip("\"'")
            continue
        if re.match(r"^profile:\s*", line):
            cfg["profile"] = line.split(":", 1)[1].strip().strip("\"'")
            continue
        if re.match(r"^package:\s*", line):
            cfg["package"] = line.split(":", 1)[1].strip().strip("\"'")
            continue
        m_cov = re.match(r"^coverage_(run|command|timeout):\s*(.*)$", line)
        if m_cov:
            val = m_cov.group(2).strip().strip("\"'")
            if m_cov.group(1) == "timeout":
                try:
                    cfg["coverage_timeout"] = int(val)
                except ValueError:
                    pass
            elif m_cov.group(1) == "run":
                if val in {"report", "auto", "run", "off"}:
                    cfg["coverage_run"] = val
            else:
                cfg["coverage_command"] = val
            continue
        m_exc = re.match(r"^coverage_exclude:\s*\[([^\]]*)\]", line)
        if m_exc:
            cfg["coverage_exclude"] = [
                s.strip().strip("\"'") for s in m_exc.group(1).split(",") if s.strip()
            ]
            continue
        if "min_new_lines_for_coverage_dup:" in stripped:
            try:
                cfg["min_new_lines_for_coverage_dup"] = int(
                    stripped.split(":", 1)[1].strip()
                )
            except ValueError:
                pass
            continue

        if stripped in {"fail_if:", "on_pull_request:"}:
            if stripped == "fail_if:":
                section = "fail_if"
            # on_pull_request: just opens a block; wait for fail_if/warn_if
            continue
        if stripped == "warn_if:":
            section = "warn_if"
            continue

        if section == "fail_if":
            if "new_secrets:" in stripped:
                cfg["fail_on_secrets"] = "true" in stripped.lower()
            m = re.search(r"new_findings_severity:\s*\[([^\]]*)\]", stripped)
            if m:
                cfg["fail_severities"] = [
                    s.strip().strip("\"'") for s in m.group(1).split(",") if s.strip()
                ]
            continue

        if section == "warn_if":
            if "new_duplication_pct" in stripped:
                cfg["warn_duplication"] = True
                m = re.search(r">\s*(\d+(?:\.\d+)?)", stripped)
                if m:
                    cfg["duplication_pct_threshold"] = float(m.group(1))
            if "changed_file_coverage_pct" in stripped:
                cfg["warn_coverage"] = True
                m = re.search(r"<\s*(\d+(?:\.\d+)?)", stripped)
                if m:
                    cfg["coverage_threshold"] = float(m.group(1))
            if "complexity" in stripped:
                cfg["warn_complexity"] = True
                m = re.search(r">\s*(\d+)", stripped)
                if m:
                    cfg["complexity_threshold"] = int(m.group(1))
            continue

    return cfg


def defaults() -> Dict[str, Any]:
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
        "coverage_run": "report",
        "coverage_command": "",
        "coverage_exclude": [],
        "coverage_timeout": 900,
        "complexity_threshold": 15,
        "warn_complexity": True,
    }


def merge(base: Dict[str, Any], overlay: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in overlay.items():
        if v is not None:
            out[k] = v
    return out


def find_app_override(repo_root: Path) -> Optional[Path]:
    for name in (".agentic-quality-gate.yml", ".agentic-quality-gate.yaml"):
        p = repo_root / name
        if p.is_file():
            return p
    return None


def resolve(
    hub_gate: Path,
    profiles_dir: Path,
    repo_root: Path,
) -> Dict[str, Any]:
    cfg = defaults()
    sources: List[str] = []

    if hub_gate.is_file():
        cfg = merge(cfg, parse_gate_like(hub_gate.read_text(encoding="utf-8")))
        sources.append(str(hub_gate))

    app_path = find_app_override(repo_root)
    app_cfg: Dict[str, Any] = {}
    if app_path:
        app_cfg = parse_gate_like(app_path.read_text(encoding="utf-8"))
        sources.append(str(app_path))

    profile = (
        (os.environ.get("AGENTIC_GATE_PROFILE") or "").strip()
        or str(app_cfg.get("profile") or "").strip()
        or str(cfg.get("profile") or "advisory").strip()
        or "advisory"
    )
    profile_file = profiles_dir / f"{profile}.yml"
    if profile_file.is_file():
        cfg = merge(cfg, parse_gate_like(profile_file.read_text(encoding="utf-8")))
        sources.append(str(profile_file))
    cfg["profile"] = profile

    if app_cfg:
        overlay = {k: v for k, v in app_cfg.items() if k != "profile"}
        cfg = merge(cfg, overlay)

    env_mode = (os.environ.get("AGENTIC_GATE_MODE") or "").strip()
    if env_mode in {"advisory", "soft_fail", "hard_fail"}:
        cfg["mode"] = env_mode

    env_pkg = (os.environ.get("AGENTIC_GATE_PACKAGE") or "").strip()
    if env_pkg:
        cfg["package"] = env_pkg

    env_cov = (os.environ.get("AGENTIC_COVERAGE_RUN") or "").strip()
    if env_cov in {"report", "auto", "run", "off"}:
        cfg["coverage_run"] = env_cov

    cfg["sources"] = sources
    return cfg


def main() -> int:
    if len(sys.argv) < 4:
        print(
            "usage: resolve-policy.py <hub-quality-gate.yml> <profiles-dir> "
            "<repo-root> [out.json]",
            file=sys.stderr,
        )
        return 2
    hub_gate = Path(sys.argv[1])
    profiles_dir = Path(sys.argv[2])
    repo_root = Path(sys.argv[3])
    out = Path(sys.argv[4]) if len(sys.argv) > 4 else None
    cfg = resolve(hub_gate, profiles_dir, repo_root)
    text = json.dumps(cfg, indent=2) + "\n"
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    print(
        f"  Policy: profile={cfg.get('profile')} mode={cfg.get('mode')} "
        f"package={cfg.get('package')} "
        f"(dup≤{cfg.get('duplication_pct_threshold')}% "
        f"complexity≤{cfg.get('complexity_threshold')})",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
