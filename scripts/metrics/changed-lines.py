#!/usr/bin/env python3
"""Write added/changed line ranges per file (Sonar "new code" definition).

Output JSON: {"path/to/file.ts": [[start, end], ...], ...}

Sources of "new" lines:
  --staged        git diff --cached
  --base <ref>    working tree vs merge-base(<ref>, HEAD): committed + staged + unstaged
  --all-lines     treat every line of the listed files as new (explicit --files runs)
Listed files that git does not report (untracked, explicit) count as fully new.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def git(*args: str) -> Optional[str]:
    try:
        res = subprocess.run(
            ["git", "-c", "core.quotepath=off", *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if res.returncode != 0:
        return None
    return res.stdout


def rev_ok(ref: str) -> bool:
    return git("rev-parse", "--verify", "--quiet", ref) is not None


def pick_base(base: str) -> Optional[str]:
    for cand in (f"origin/{base}", base):
        if rev_ok(cand):
            mb = git("merge-base", cand, "HEAD")
            if mb and mb.strip():
                return mb.strip()
            return cand
    if rev_ok("HEAD~1"):
        return "HEAD~1"
    return None


def parse_diff(text: str) -> Dict[str, List[Tuple[int, int]]]:
    out: Dict[str, List[Tuple[int, int]]] = {}
    cur: Optional[str] = None
    for line in text.splitlines():
        if line.startswith("+++ "):
            tgt = line[4:].strip()
            cur = None if tgt == "/dev/null" else (tgt[2:] if tgt.startswith("b/") else tgt)
        elif line.startswith("@@") and cur:
            m = HUNK.match(line)
            if not m:
                continue
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) is not None else 1
            if count > 0:
                out.setdefault(cur, []).append((start, start + count - 1))
    return out


def merge(a: Dict[str, List[Tuple[int, int]]], b: Dict[str, List[Tuple[int, int]]]):
    for k, v in b.items():
        a.setdefault(k, []).extend(v)


def normalize(ranges: List[Tuple[int, int]]) -> List[List[int]]:
    out: List[List[int]] = []
    for s, e in sorted(ranges):
        if out and s <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def line_count(path: Path) -> int:
    try:
        with path.open("rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--changed-files", help="file listing changed paths (one per line)")
    ap.add_argument("--staged", action="store_true")
    ap.add_argument("--base", default="main")
    ap.add_argument("--all-lines", action="store_true")
    args = ap.parse_args()

    changed: List[str] = []
    if args.changed_files and Path(args.changed_files).is_file():
        changed = [
            ln.strip().replace("\\", "/")
            for ln in Path(args.changed_files).read_text().splitlines()
            if ln.strip()
        ]

    ranges: Dict[str, List[Tuple[int, int]]] = {}
    if not args.all_lines:
        if args.staged:
            diff = git("diff", "--cached", "-U0", "--no-color", "--no-ext-diff", "--diff-filter=ACMR")
            if diff:
                merge(ranges, parse_diff(diff))
        else:
            base = pick_base(args.base)
            if base:
                diff = git("diff", base, "-U0", "--no-color", "--no-ext-diff", "--diff-filter=ACMR")
                if diff:
                    merge(ranges, parse_diff(diff))

    for rel in changed:
        if rel in ranges:
            continue
        n = line_count(Path(rel))
        if n:
            ranges[rel] = [(1, n)]

    result = {k: normalize(v) for k, v in ranges.items()}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    total = sum(e - s + 1 for v in result.values() for s, e in v)
    print(f"  Changed lines: {total} across {len(result)} file(s) → {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
