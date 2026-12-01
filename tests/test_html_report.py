"""Tests for the HTML report generator (scripts/metrics/render-report.py)."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("render_report", ROOT / "scripts" / "metrics" / "render-report.py")
rr = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(rr)

TEMPLATE = (ROOT / "templates" / "report.html").read_text(encoding="utf-8")


def finding(**kw):
    base = {
        "engine": "semgrep",
        "rule_id": "demo.rule",
        "severity": "warning",
        "category": "security",
        "path": "src/a.ts",
        "start_line": 2,
        "end_line": 2,
        "message": "Demo finding",
        "remediation": "Fix it",
        "in_pr_diff": True,
    }
    base.update(kw)
    return base


class ReportCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.repo = self.root / "app"
        self.repo.mkdir()
        (self.repo / "src").mkdir()
        (self.repo / "src" / "a.ts").write_text("line1\nconst x = eval(y);\nline3\nline4\n", encoding="utf-8")
        self.tmp = self.root / "tmp"
        self.tmp.mkdir()
        self.reports = self.root / "reports"
        os.environ["AGENTIC_REPORT_DIR"] = str(self.reports)
        os.environ["AGENTIC_METRICS_DIR"] = str(self.root / "metrics")
        self.addCleanup(os.environ.pop, "AGENTIC_REPORT_DIR", None)
        self.addCleanup(os.environ.pop, "AGENTIC_METRICS_DIR", None)

    def write(self, name, obj):
        (self.tmp / name).write_text(json.dumps(obj), encoding="utf-8")

    def build(self, findings, gate=None, **kw):
        self.write("findings.json", {"findings": findings})
        self.write(
            "gate-result.json",
            gate
            or {
                "status": "warn",
                "mode": "advisory",
                "blocking": False,
                "new_lines": 50,
                "min_new_lines_for_coverage_dup": 20,
                "coverage_dup_gates_applied": True,
                "counts": {},
                "fail_reasons": [],
                "warn_reasons": [],
            },
        )
        self.write("engine-status.json", {"engines": {"semgrep": {"status": "ok", "reason": "scanned"}}})
        return rr.build_report_data(self.tmp, self.repo, **kw)


class DataTests(ReportCase):
    def test_report_dir_is_outside_repo_and_stable(self):
        a = rr.report_dir(self.repo)
        b = rr.report_dir(self.repo)
        self.assertEqual(a, b)
        self.assertNotIn(str(self.repo.resolve()), str(a))
        self.assertTrue(str(a).startswith(str(self.reports)))

    def test_snippet_highlights_finding_line(self):
        data = self.build([finding()])
        snip = data["findings"][0]["snippet"]
        self.assertEqual(snip["hl"], [2, 2])
        self.assertIn("const x = eval(y);", snip["lines"][snip["hl"][0] - snip["start"]])

    def test_secret_snippet_is_withheld(self):
        data = self.build([finding(category="secret", rule_id="detected-aws-key")])
        f = data["findings"][0]
        self.assertIsNone(f["snippet"])
        self.assertTrue(f["snippet_hidden"])

    def test_secret_like_rule_id_is_withheld_even_if_category_differs(self):
        data = self.build([finding(category="security", rule_id="agentic.ts.hardcoded-password")])
        self.assertTrue(data["findings"][0]["snippet_hidden"])

    def test_path_traversal_is_not_read(self):
        outside = self.root / "outside.txt"
        outside.write_text("TOP SECRET", encoding="utf-8")
        data = self.build([finding(path="../outside.txt", start_line=1, end_line=1)])
        self.assertIsNone(data["findings"][0]["snippet"])
        self.assertNotIn("TOP SECRET", json.dumps(data))

    def test_symlink_escape_is_not_read(self):
        outside = self.root / "outside.txt"
        outside.write_text("TOP SECRET", encoding="utf-8")
        os.symlink(outside, self.repo / "src" / "link.ts")
        data = self.build([finding(path="src/link.ts", start_line=1, end_line=1)])
        self.assertIsNone(data["findings"][0]["snippet"])
        self.assertNotIn("TOP SECRET", json.dumps(data))

    def test_tiny_change_marks_gates_as_not_enforced(self):
        gate = {
            "status": "pass",
            "mode": "advisory",
            "new_lines": 4,
            "min_new_lines_for_coverage_dup": 20,
            "coverage_dup_gates_applied": False,
            "counts": {},
        }
        self.write("coverage-summary.json", {"new_code_coverage_pct": 10.0, "covered": 1, "coverable": 10, "threshold": 80, "files": []})
        self.write("quality-package.json", {"coverage_threshold": 80, "duplication_max_pct": 3, "complexity_threshold": 15})
        data = self.build([], gate=gate)
        states = {c["id"]: c["state"] for c in data["conditions"]}
        self.assertEqual(states["coverage"], "info")
        self.assertEqual(states["security"], "pass")

    def test_conditions_fail_and_warn(self):
        gate = {
            "status": "fail",
            "mode": "advisory",
            "new_lines": 100,
            "min_new_lines_for_coverage_dup": 20,
            "coverage_dup_gates_applied": True,
            "counts": {"security_hotspots": 2, "secrets": 1},
        }
        self.write("coverage-summary.json", {"new_code_coverage_pct": 50.0, "covered": 5, "coverable": 10, "threshold": 80, "files": []})
        data = self.build([], gate=gate)
        states = {c["id"]: c["state"] for c in data["conditions"]}
        self.assertEqual(states["security"], "fail")
        self.assertEqual(states["secrets"], "fail")
        self.assertEqual(states["coverage"], "warn")

    def test_failed_scanner_is_a_failed_condition(self):
        self.write("findings.json", {"findings": []})
        self.write("gate-result.json", {"status": "fail", "counts": {}})
        self.write("engine-status.json", {"engines": {"jscpd": {"status": "failed", "reason": "crashed"}}})
        data = rr.build_report_data(self.tmp, self.repo)
        cond = next(c for c in data["conditions"] if c["id"] == "scanners")
        self.assertEqual(cond["state"], "fail")

    def test_missing_artifacts_do_not_crash(self):
        data = rr.build_report_data(self.tmp, self.repo)
        self.assertEqual(data["gate"]["status"], "na")
        html = rr.render_html(TEMPLATE, data)
        self.assertNotIn("__AQG_DATA__", html)
        self.assertIn("Quality gate report", html)

    def test_findings_are_capped(self):
        many = [finding(path=f"src/f{i}.ts", start_line=1) for i in range(rr.MAX_FINDINGS + 30)]
        data = self.build(many)
        self.assertEqual(len(data["findings"]), rr.MAX_FINDINGS)
        self.assertEqual(data["findings_truncated"], 30)

    def test_history_is_filtered_to_this_repo(self):
        mdir = self.root / "metrics"
        mdir.mkdir()
        rows = [
            {"ts": 1, "repo": str(self.repo.resolve()), "status": "pass", "findings": {"finding_count": 1}, "new_code_coverage_pct": 90},
            {"ts": 2, "repo": "/some/other", "status": "fail", "findings": {"finding_count": 9}},
        ]
        (mdir / "history.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        data = self.build([])
        self.assertEqual([h["ts"] for h in data["history"]], [1])


class RenderTests(ReportCase):
    def test_hostile_text_cannot_break_out_of_the_data_block(self):
        evil = "</script><img src=x onerror=alert(1)> \u2028 & <!--"
        data = self.build([finding(message=evil, remediation=evil, rule_id="r<>")])
        html = rr.render_html(TEMPLATE, data)
        self.assertEqual(html.count("</script>"), 2, "only the data block and the app script may close")
        self.assertNotIn("<img src=x", html)
        block = re.search(r'<script id="aqg-data" type="application/json">(.*?)</script>', html, re.DOTALL).group(1)
        self.assertEqual(json.loads(block)["findings"][0]["message"], evil)

    def test_csp_hashes_match_inline_blocks(self):
        html = rr.render_html(TEMPLATE, self.build([]))
        for tag, directive in (("script", "script-src"), ("style", "style-src")):
            body = re.search(rf'<{tag} id="aqg-(?:app|style)">(.*?)</{tag}>', html, re.DOTALL).group(1)
            digest = "sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
            self.assertIn(f"{directive} '{digest}'", html)

    def test_template_uses_no_innerhtml_or_network(self):
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "fetch(", "XMLHttpRequest", "http://", "https://"):
            if banned == "http://":
                # the SVG namespace is the only permitted URL
                cleaned = TEMPLATE.replace("http://www.w3.org/2000/svg", "")
                self.assertNotIn(banned, cleaned)
            else:
                self.assertNotIn(banned, TEMPLATE, banned)

    def test_write_report_is_private_overwrites_and_prunes_history(self):
        out = self.reports / "x"
        html = rr.render_html(TEMPLATE, self.build([]))
        for i in range(rr.KEEP_HISTORY_FILES + 4):
            rr.write_report(html, out, "pass", now=1_700_000_000 + i)
        latest = out / "latest.html"
        self.assertTrue(latest.is_file())
        self.assertEqual(oct(latest.stat().st_mode & 0o777), "0o600")
        self.assertEqual(len(list((out / "history").glob("*.html"))), rr.KEEP_HISTORY_FILES)

    def test_lizard_top_functions(self):
        (self.tmp / "lizard-raw.csv").write_text(
            '3,21,50,4,14,"shippingCost@1-14@src/rules.ts","src/rules.ts","shippingCost","shippingCost(a)",1,14\n'
            '1,2,5,0,2,"f@1-2@src/b.ts","src/b.ts","f","f()",1,2\n',
            encoding="utf-8",
        )
        res = rr.parse_lizard(self.tmp / "lizard-raw.csv")
        self.assertEqual(res["max"], 21)
        self.assertEqual(res["top"][0]["function"], "shippingCost")


class OpenInBrowserTests(ReportCase):
    def make_report(self) -> Path:
        report = self.root / "latest.html"
        report.write_text("<html></html>", encoding="utf-8")
        return report

    def test_macos_opens_with_the_default_browser_app_not_the_editor(self):
        report = self.make_report()
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(rr.sys, "platform", "darwin"), mock.patch.object(
            rr, "macos_default_browser_app", return_value="/Applications/Google Chrome.app"
        ), mock.patch.object(rr.subprocess, "run", side_effect=fake_run), mock.patch.object(
            rr.webbrowser, "open"
        ) as wb:
            self.assertTrue(rr.open_in_default_browser(report))
        self.assertEqual(calls, [["open", "-a", "/Applications/Google Chrome.app", str(report.resolve())]])
        wb.assert_not_called()

    def test_falls_back_to_webbrowser_when_no_default_app_is_found(self):
        report = self.make_report()
        with mock.patch.object(rr.sys, "platform", "darwin"), mock.patch.object(
            rr, "macos_default_browser_app", return_value=None
        ), mock.patch.object(rr.webbrowser, "open", return_value=True) as wb:
            self.assertTrue(rr.open_in_default_browser(report))
        wb.assert_called_once_with(report.resolve().as_uri())

    def test_other_platforms_use_webbrowser(self):
        report = self.make_report()
        with mock.patch.object(rr.sys, "platform", "linux"), mock.patch.object(
            rr.webbrowser, "open", return_value=True
        ) as wb:
            self.assertTrue(rr.open_in_default_browser(report))
        wb.assert_called_once()

    def test_missing_report_is_not_opened(self):
        with mock.patch.object(rr.webbrowser, "open") as wb:
            self.assertFalse(rr.open_in_default_browser(self.root / "nope.html"))
        wb.assert_not_called()


if __name__ == "__main__":
    unittest.main()
