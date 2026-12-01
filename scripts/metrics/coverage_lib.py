#!/usr/bin/env python3
"""Line-level coverage report parsing (Sonar-style import model).

Sonar does not measure coverage — it imports reports produced by the test run.
This module does the same: it reads lcov / Istanbul / Cobertura / JaCoCo / Go
cover profiles into ``{repo_relative_path: {line: hits}}`` maps so the gate can
compute *coverage on new code* (covered new lines / coverable new lines).
"""
from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

LineMap = Dict[int, int]
FileMaps = Dict[str, LineMap]

PRUNE_DIRS = {
    "node_modules",
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".tox",
    ".gradle",
    ".idea",
    "site-packages",
    ".agentic-quality-gate",
    ".next",
    ".nuxt",
    ".terraform",
    ".pnpm-store",
    ".cache",
}
MAX_WALK_DEPTH = 7
MAX_REPORT_BYTES = 200 * 1024 * 1024

LCOV_NAMES = re.compile(r"^(lcov(\..+)?\.info|.+\.lcov)$")
ISTANBUL_NAMES = re.compile(r"^(.*coverage-final\.json)$")
COBERTURA_NAMES = re.compile(
    r"^(cobertura(-coverage)?\.xml|coverage\.xml|coverage\.cobertura\.xml)$"
)
JACOCO_NAMES = re.compile(r"^(jacoco.*\.xml)$", re.IGNORECASE)
GO_NAMES = re.compile(r"^(coverage\.out|cover\.out|c\.out|coverage\.txt|coverprofile\.out)$")


def norm_path(path: str) -> str:
    p = (path or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def relativize(path: str, work: Optional[Path]) -> str:
    """Make absolute report paths repo-relative when they live under ``work``."""
    p = norm_path(path)
    if work is not None and p.startswith("/"):
        w = str(work.resolve()).replace("\\", "/").rstrip("/") + "/"
        if p.startswith(w):
            return p[len(w):]
    return p


def _bump(files: FileMaps, path: str, line: int, hits: int) -> None:
    if line <= 0:
        return
    m = files.setdefault(path, {})
    if hits > m.get(line, -1):
        m[line] = hits


def parse_lcov(text: str, work: Optional[Path] = None) -> FileMaps:
    out: FileMaps = {}
    cur: Optional[str] = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("SF:"):
            cur = relativize(line[3:], work)
            out.setdefault(cur, {})
        elif line.startswith("DA:") and cur is not None:
            parts = line[3:].split(",")
            if len(parts) >= 2:
                try:
                    _bump(out, cur, int(parts[0]), int(float(parts[1])))
                except ValueError:
                    continue
        elif line == "end_of_record":
            cur = None
    return {k: v for k, v in out.items() if v}


def parse_istanbul(path: Path, work: Optional[Path] = None) -> FileMaps:
    out: FileMaps = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    if not isinstance(data, dict):
        return out
    for key, entry in data.items():
        if not isinstance(entry, dict):
            continue
        smap = entry.get("statementMap") or {}
        hits = entry.get("s") or {}
        rel = relativize(entry.get("path") or key, work)
        for sid, loc in smap.items():
            try:
                line = int((loc.get("start") or {}).get("line") or 0)
                _bump(out, rel, line, int(hits.get(sid) or 0))
            except (TypeError, ValueError, AttributeError):
                continue
    return {k: v for k, v in out.items() if v}


def parse_cobertura(path: Path, work: Optional[Path] = None) -> FileMaps:
    out: FileMaps = {}
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return out
    sources = [
        (s.text or "").strip() for s in root.iter("source") if (s.text or "").strip()
    ]
    for cls in root.iter("class"):
        filename = norm_path(cls.attrib.get("filename") or "")
        if not filename:
            continue
        rel = filename
        if not filename.startswith("/"):
            for src in sources:
                cand = norm_path(src).rstrip("/") + "/" + filename
                if work is not None and cand.startswith(
                    str(work.resolve()).replace("\\", "/").rstrip("/") + "/"
                ):
                    rel = relativize(cand, work)
                    break
        else:
            rel = relativize(filename, work)
        for ln in cls.iter("line"):
            try:
                _bump(
                    out,
                    rel,
                    int(ln.attrib.get("number") or 0),
                    int(float(ln.attrib.get("hits") or 0)),
                )
            except ValueError:
                continue
    return {k: v for k, v in out.items() if v}


def parse_jacoco(path: Path, work: Optional[Path] = None) -> FileMaps:
    out: FileMaps = {}
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return out
    for pkg in root.iter("package"):
        pname = norm_path(pkg.attrib.get("name") or "")
        for sf in pkg.iter("sourcefile"):
            name = sf.attrib.get("name") or ""
            if not name:
                continue
            rel = f"{pname}/{name}" if pname else name
            for ln in sf.iter("line"):
                try:
                    nr = int(ln.attrib.get("nr") or 0)
                    ci = int(ln.attrib.get("ci") or 0)
                    mi = int(ln.attrib.get("mi") or 0)
                except ValueError:
                    continue
                if ci + mi == 0:
                    continue  # non-executable per JaCoCo
                _bump(out, rel, nr, ci)
    return {k: v for k, v in out.items() if v}


_GO_LINE = re.compile(r"^(.+?):(\d+)\.\d+,(\d+)\.\d+\s+(\d+)\s+(\d+)\s*$")


def parse_gocover(text: str, work: Optional[Path] = None) -> FileMaps:
    out: FileMaps = {}
    for raw in text.splitlines():
        m = _GO_LINE.match(raw.strip())
        if not m:
            continue
        rel = relativize(m.group(1), work)
        start, end, count = int(m.group(2)), int(m.group(3)), int(m.group(5))
        for ln in range(start, end + 1):
            _bump(out, rel, ln, count)
    return {k: v for k, v in out.items() if v}


@dataclass
class Report:
    path: Path
    fmt: str
    files: FileMaps
    mtime: float = 0.0


@dataclass
class Discovery:
    reports: List[Report] = field(default_factory=list)

    def merged(self) -> FileMaps:
        merged: FileMaps = {}
        for rep in self.reports:
            for path, lines in rep.files.items():
                m = merged.setdefault(path, {})
                for ln, hits in lines.items():
                    if hits > m.get(ln, -1):
                        m[ln] = hits
        return merged

    @property
    def newest_mtime(self) -> float:
        return max((r.mtime for r in self.reports), default=0.0)


def _sniff_xml(path: Path) -> Optional[str]:
    try:
        head = path.read_bytes()[:2048].decode("utf-8", errors="replace")
    except OSError:
        return None
    if "<report" in head and "jacoco" in head.lower():
        return "jacoco"
    if "<coverage" in head:
        return "cobertura"
    return None


def _is_go_profile(path: Path) -> bool:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            return fh.readline().startswith("mode:")
    except OSError:
        return False


def classify(path: Path) -> Optional[str]:
    name = path.name
    if LCOV_NAMES.match(name):
        return "lcov"
    if ISTANBUL_NAMES.match(name):
        return "istanbul"
    if JACOCO_NAMES.match(name) and path.suffix == ".xml":
        return "jacoco"
    if COBERTURA_NAMES.match(name):
        return _sniff_xml(path) or "cobertura"
    if GO_NAMES.match(name) and _is_go_profile(path):
        return "go"
    return None


def iter_report_paths(roots: Iterable[Path]) -> Iterable[Path]:
    seen: set = set()
    for root in roots:
        if root.is_file():
            if root not in seen:
                seen.add(root)
                yield root
            continue
        if not root.is_dir():
            continue
        base_depth = len(root.resolve().parts)
        for cur, dirs, files in os.walk(root):
            depth = len(Path(cur).resolve().parts) - base_depth
            dirs[:] = [d for d in dirs if d not in PRUNE_DIRS]
            if depth >= MAX_WALK_DEPTH:
                dirs[:] = []
            for fn in files:
                p = Path(cur) / fn
                if p in seen:
                    continue
                seen.add(p)
                yield p


def load_report(path: Path, work: Optional[Path]) -> Optional[Report]:
    fmt = classify(path)
    if not fmt:
        return None
    try:
        st = path.stat()
        if st.st_size > MAX_REPORT_BYTES or st.st_size == 0:
            return None
        if fmt == "lcov":
            files = parse_lcov(path.read_text(encoding="utf-8", errors="replace"), work)
        elif fmt == "istanbul":
            files = parse_istanbul(path, work)
        elif fmt == "cobertura":
            files = parse_cobertura(path, work)
        elif fmt == "jacoco":
            files = parse_jacoco(path, work)
        elif fmt == "go":
            files = parse_gocover(path.read_text(encoding="utf-8", errors="replace"), work)
        else:
            return None
    except OSError:
        return None
    if not files:
        return None
    return Report(path=path, fmt=fmt, files=files, mtime=st.st_mtime)


def discover(roots: Iterable[Path], work: Optional[Path]) -> Discovery:
    disc = Discovery()
    for p in iter_report_paths(roots):
        rep = load_report(p, work)
        if rep:
            disc.reports.append(rep)
    return disc


def match_file(changed: str, cov: FileMaps) -> Optional[Tuple[str, LineMap]]:
    """Map a repo-relative changed path to a report entry (suffix-aware)."""
    changed = norm_path(changed)
    if changed in cov:
        return changed, cov[changed]
    longer = [k for k in cov if k.endswith("/" + changed)]
    if longer:
        k = min(longer, key=len)
        return k, cov[k]
    shorter = [k for k in cov if changed.endswith("/" + k)]
    if shorter:
        k = max(shorter, key=len)
        return k, cov[k]
    base = Path(changed).name
    same = [k for k in cov if Path(k).name == base]
    if len(same) == 1:
        return same[0], cov[same[0]]
    return None


def compress_ranges(lines: Iterable[int]) -> List[Tuple[int, int]]:
    out: List[Tuple[int, int]] = []
    for ln in sorted(set(lines)):
        if out and ln == out[-1][1] + 1:
            out[-1] = (out[-1][0], ln)
        else:
            out.append((ln, ln))
    return out


def format_ranges(ranges: List[Tuple[int, int]], limit: int = 8) -> str:
    parts = [f"{a}" if a == b else f"{a}-{b}" for a, b in ranges[:limit]]
    if len(ranges) > limit:
        parts.append(f"+{len(ranges) - limit} more")
    return ", ".join(parts)
