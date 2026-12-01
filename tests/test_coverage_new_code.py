#!/usr/bin/env python3
"""Tests for Coverage on New Code (parsers, diff lines, normalizer).

Run: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

METRICS = Path(__file__).resolve().parent.parent / "scripts" / "metrics"
sys.path.insert(0, str(METRICS))
import coverage_lib as cl  # noqa: E402


def run(cmd, cwd, check=True):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=check)


class ParserTests(unittest.TestCase):
    def test_lcov_relative_and_absolute(self):
        work = Path("/repo")
        text = "SF:/repo/src/a.ts\nDA:1,1\nDA:2,0\nend_of_record\nSF:src/b.ts\nDA:5,3\nend_of_record\n"
        out = cl.parse_lcov(text, work)
        self.assertEqual(out["src/a.ts"], {1: 1, 2: 0})
        self.assertEqual(out["src/b.ts"], {5: 3})

    def test_go_profile_spans_lines(self):
        text = "mode: set\nexample.com/m/pkg/f.go:10.2,12.3 2 1\nexample.com/m/pkg/f.go:20.1,20.9 1 0\n"
        out = cl.parse_gocover(text)
        lm = out["example.com/m/pkg/f.go"]
        self.assertEqual([lm[10], lm[11], lm[12]], [1, 1, 1])
        self.assertEqual(lm[20], 0)
        self.assertIsNotNone(cl.match_file("pkg/f.go", out))

    def test_jacoco_package_path_matches_changed_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "jacoco.xml"
            p.write_text(
                '<report name="x"><package name="com/acme"><sourcefile name="Foo.java">'
                '<line nr="3" mi="0" ci="2"/><line nr="4" mi="1" ci="0"/><line nr="5" mi="0" ci="0"/>'
                "</sourcefile></package></report>"
            )
            out = cl.parse_jacoco(p)
            self.assertEqual(out["com/acme/Foo.java"], {3: 2, 4: 0})  # nr 5 non-executable
            m = cl.match_file("src/main/java/com/acme/Foo.java", out)
            self.assertIsNotNone(m)

    def test_cobertura_sources_relativized(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d).resolve()
            p = work / "coverage.xml"
            p.write_text(
                f"<coverage><sources><source>{work}/src</source></sources><packages><package>"
                '<classes><class filename="pkg/m.py"><lines><line number="1" hits="1"/>'
                '<line number="2" hits="0"/></lines></class></classes></package></packages></coverage>'
            )
            out = cl.parse_cobertura(p, work)
            self.assertIn("src/pkg/m.py", out)
            self.assertEqual(out["src/pkg/m.py"], {1: 1, 2: 0})

    def test_istanbul_statement_lines_use_max_hits(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "coverage-final.json"
            p.write_text(
                json.dumps(
                    {
                        "/w/src/x.ts": {
                            "path": "/w/src/x.ts",
                            "statementMap": {
                                "0": {"start": {"line": 1}, "end": {"line": 1}},
                                "1": {"start": {"line": 1}, "end": {"line": 1}},
                                "2": {"start": {"line": 2}, "end": {"line": 2}},
                            },
                            "s": {"0": 0, "1": 4, "2": 0},
                        }
                    }
                )
            )
            out = cl.parse_istanbul(p, Path("/w"))
            self.assertEqual(out["src/x.ts"], {1: 4, 2: 0})

    def test_ranges(self):
        r = cl.compress_ranges([1, 2, 3, 7, 9, 10])
        self.assertEqual(r, [(1, 3), (7, 7), (9, 10)])
        self.assertEqual(cl.format_ranges(r), "1-3, 7, 9-10")


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmpdir.name).resolve()
        run(["git", "init", "-q", "-b", "main"], self.repo)
        run(["git", "config", "user.email", "t@t"], self.repo)
        run(["git", "config", "user.name", "t"], self.repo)
        (self.repo / "src").mkdir()
        (self.repo / "src" / "old.ts").write_text("export const a = 1;\n")
        run(["git", "add", "."], self.repo)
        run(["git", "commit", "-qm", "base"], self.repo)
        run(["git", "checkout", "-qb", "feature"], self.repo)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _gate_tmp(self) -> Path:
        t = self.repo / ".agentic-quality-gate" / "tmp"
        t.mkdir(parents=True, exist_ok=True)
        return t

    def _run_normalize(self, tmp: Path, threshold="80"):
        out = tmp / "coverage-findings.json"
        run(
            [
                sys.executable,
                str(METRICS / "normalize-coverage.py"),
                str(tmp / "pr-changed-files.txt"),
                str(out),
                threshold,
                str(tmp),
                str(self.repo),
            ],
            self.repo,
        )
        return json.loads(out.read_text())

    def test_new_code_coverage_percentage_and_uncovered_lines(self):
        # 10 executable new lines; report covers 6 → 60%
        body = "\n".join(f"const v{i} = {i};" for i in range(1, 11)) + "\n"
        (self.repo / "src" / "new.ts").write_text(body)
        # also modify old.ts on a line that is not executable per report
        (self.repo / "src" / "old.ts").write_text("export const a = 1;\n// comment\n")
        run(["git", "add", "."], self.repo)
        tmp = self._gate_tmp()
        (tmp / "pr-changed-files.txt").write_text("src/new.ts\nsrc/old.ts\n")
        run(
            [
                sys.executable,
                str(METRICS / "changed-lines.py"),
                str(tmp / "pr-changed-lines.json"),
                "--changed-files",
                str(tmp / "pr-changed-files.txt"),
                "--staged",
            ],
            self.repo,
        )
        lines = json.loads((tmp / "pr-changed-lines.json").read_text())
        self.assertEqual(lines["src/new.ts"], [[1, 10]])
        self.assertEqual(lines["src/old.ts"], [[2, 2]])

        da = "".join(f"DA:{i},{1 if i <= 6 else 0}\n" for i in range(1, 11))
        (self.repo / "coverage").mkdir()
        (self.repo / "coverage" / "lcov.info").write_text(
            f"SF:{self.repo}/src/new.ts\n{da}end_of_record\n"
            f"SF:src/old.ts\nDA:1,1\nend_of_record\n"
        )
        findings = self._run_normalize(tmp)
        overall = next(f for f in findings if f["rule_id"] == "new_code_coverage_overall")
        self.assertEqual(overall["raw"]["pct"], 60.0)
        self.assertEqual(overall["raw"]["covered"], 6)
        self.assertEqual(overall["raw"]["coverable"], 10)
        self.assertEqual(overall["severity"], "warning")
        per_file = next(f for f in findings if f["rule_id"] == "new_code_coverage")
        self.assertEqual(per_file["path"], "src/new.ts")
        self.assertEqual(per_file["start_line"], 7)
        self.assertIn("7-10", per_file["message"])

    def test_passing_coverage_downgrades_per_file_to_info(self):
        body = "\n".join(f"const v{i} = {i};" for i in range(1, 11)) + "\n"
        (self.repo / "src" / "new.ts").write_text(body)
        (self.repo / "src" / "other.ts").write_text(body)
        run(["git", "add", "."], self.repo)
        tmp = self._gate_tmp()
        (tmp / "pr-changed-files.txt").write_text("src/new.ts\nsrc/other.ts\n")
        (tmp / "pr-changed-lines.json").write_text(
            json.dumps({"src/new.ts": [[1, 10]], "src/other.ts": [[1, 10]]})
        )
        (self.repo / "lcov.info").write_text(
            "SF:src/new.ts\n"
            + "".join(f"DA:{i},{0 if i <= 4 else 1}\n" for i in range(1, 11))
            + "end_of_record\nSF:src/other.ts\n"
            + "".join(f"DA:{i},1\n" for i in range(1, 11))
            + "end_of_record\n"
        )
        findings = self._run_normalize(tmp)
        overall = next(f for f in findings if f["rule_id"] == "new_code_coverage_overall")
        self.assertEqual(overall["raw"]["pct"], 80.0)
        self.assertFalse(overall["raw"]["under"])
        self.assertEqual(overall["severity"], "info")
        pf = next(f for f in findings if f["rule_id"] == "new_code_coverage")
        self.assertEqual(pf["severity"], "info")

    def test_file_missing_from_report_is_flagged_unmeasured(self):
        body = "\n".join(f"const v{i} = {i};" for i in range(1, 11)) + "\n"
        (self.repo / "src" / "ghost.ts").write_text(body)
        run(["git", "add", "."], self.repo)
        tmp = self._gate_tmp()
        (tmp / "pr-changed-files.txt").write_text("src/ghost.ts\n")
        (tmp / "pr-changed-lines.json").write_text(json.dumps({"src/ghost.ts": [[1, 10]]}))
        (self.repo / "lcov.info").write_text("SF:src/old.ts\nDA:1,1\nend_of_record\n")
        findings = self._run_normalize(tmp)
        un = [f for f in findings if f["rule_id"] == "coverage_file_unmeasured"]
        self.assertEqual(len(un), 1)
        self.assertEqual(un[0]["severity"], "warning")

    def test_no_report_emits_info_with_hint(self):
        (self.repo / "src" / "new.ts").write_text("const a = 1;\n" * 8)
        run(["git", "add", "."], self.repo)
        tmp = self._gate_tmp()
        (tmp / "pr-changed-files.txt").write_text("src/new.ts\n")
        findings = self._run_normalize(tmp)
        self.assertEqual(findings[0]["rule_id"], "coverage_report_missing")
        self.assertEqual(findings[0]["severity"], "info")

    def test_test_files_and_configs_are_excluded(self):
        (self.repo / "src" / "a.spec.ts").write_text("x\n" * 10)
        (self.repo / "jest.config.ts").write_text("x\n" * 10)
        tmp = self._gate_tmp()
        (tmp / "pr-changed-files.txt").write_text("src/a.spec.ts\njest.config.ts\n")
        self.assertEqual(self._run_normalize(tmp), [])


if __name__ == "__main__":
    unittest.main()
