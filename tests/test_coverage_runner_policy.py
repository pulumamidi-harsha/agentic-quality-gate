#!/usr/bin/env python3
"""Tests for the opt-in coverage test runner and coverage policy keys."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

METRICS = Path(__file__).resolve().parent.parent / "scripts" / "metrics"
sys.path.insert(0, str(METRICS))


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, METRICS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


runner = load("run_coverage_tests", "run-coverage-tests.py")
policy = load("resolve_policy", "resolve-policy.py")


class DetectTests(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = Path(self._d.name)

    def tearDown(self):
        self._d.cleanup()

    def test_node_prefers_test_cov_script_and_pnpm(self):
        (self.root / "package.json").write_text(
            json.dumps({"scripts": {"test": "jest", "test:cov": "jest --coverage"}})
        )
        (self.root / "pnpm-lock.yaml").write_text("")
        (self.root / "node_modules").mkdir()
        cmd, shown, why = runner.detect(self.root, self.root)
        self.assertEqual(cmd, ["pnpm", "run", "test:cov"])
        self.assertEqual(why, "")

    def test_node_without_node_modules_explains_why(self):
        (self.root / "package.json").write_text(json.dumps({"scripts": {"test:cov": "x"}}))
        (self.root / "pnpm-lock.yaml").write_text("")
        cmd, _, why = runner.detect(self.root, self.root)
        self.assertIsNone(cmd)
        self.assertIn("pnpm install", why)

    def test_node_falls_back_to_jest_dependency(self):
        (self.root / "package.json").write_text(
            json.dumps({"devDependencies": {"jest": "30"}, "scripts": {"test": "jest"}})
        )
        (self.root / "node_modules").mkdir()
        cmd, _, _ = runner.detect(self.root, self.root)
        self.assertIn("jest", cmd)
        self.assertIn("--coverage", cmd)

    def test_go_module(self):
        (self.root / "go.mod").write_text("module x\n")
        cmd, _, _ = runner.detect(self.root, self.root)
        self.assertEqual(cmd[:2], ["go", "test"])

    def test_java_without_jacoco_explains_why(self):
        (self.root / "pom.xml").write_text("<project></project>")
        cmd, _, why = runner.detect(self.root, self.root)
        self.assertIsNone(cmd)
        self.assertIn("jacoco", why)

    def test_unknown_stack_suggests_coverage_command(self):
        cmd, _, why = runner.detect(self.root, self.root)
        self.assertIsNone(cmd)
        self.assertIn("coverage_command", why)


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = Path(self._d.name)

    def tearDown(self):
        self._d.cleanup()

    def _run(self, *extra):
        status = self.root / "status.json"
        subprocess.run(
            [sys.executable, str(METRICS / "run-coverage-tests.py"), str(self.root), str(status), *extra],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(status.read_text())

    def test_custom_command_runs_and_writes_report(self):
        st = self._run("--command", "printf 'SF:a.ts\\nDA:1,1\\nend_of_record\\n' > lcov.info", "--tmp", str(self.root))
        self.assertTrue(st["ran"])
        self.assertEqual(st["exit_code"], 0)
        self.assertTrue((self.root / "lcov.info").is_file())

    def test_failing_tests_are_recorded_not_fatal(self):
        st = self._run("--command", "echo boom; exit 3", "--tmp", str(self.root))
        self.assertTrue(st["ran"])
        self.assertEqual(st["exit_code"], 3)
        self.assertIn("boom", st["reason"])

    def test_hung_command_is_killed_by_timeout(self):
        t0 = time.time()
        st = self._run("--command", "sleep 30", "--timeout", "2", "--tmp", str(self.root))
        self.assertEqual(st["exit_code"], 124)
        self.assertLess(time.time() - t0, 15)

    def test_auto_skips_when_report_is_fresh(self):
        (self.root / "lcov.info").write_text("SF:a.ts\nDA:1,1\nend_of_record\n")
        st = self._run("--mode", "auto", "--command", "exit 9", "--tmp", str(self.root))
        self.assertFalse(st["ran"])
        self.assertIn("fresh", st["reason"])

    def test_auto_reruns_when_report_is_stale(self):
        report = self.root / "lcov.info"
        report.write_text("SF:a.ts\nDA:1,1\nend_of_record\n")
        old = time.time() - 3600
        os.utime(report, (old, old))
        (self.root / "a.ts").write_text("const a = 1;\n")
        (self.root / "changed.txt").write_text("a.ts\n")
        st = self._run(
            "--mode", "auto", "--command", "true",
            "--changed-files", str(self.root / "changed.txt"), "--tmp", str(self.root),
        )
        self.assertTrue(st["ran"])


class PolicyTests(unittest.TestCase):
    def test_app_override_coverage_keys(self):
        cfg = policy.parse_gate_like(
            'coverage_run: auto\ncoverage_command: "pnpm test:cov"\n'
            'coverage_exclude: ["src/gen/**", "*.proto.ts"]\ncoverage_timeout: 120\n'
        )
        self.assertEqual(cfg["coverage_run"], "auto")
        self.assertEqual(cfg["coverage_command"], "pnpm test:cov")
        self.assertEqual(cfg["coverage_exclude"], ["src/gen/**", "*.proto.ts"])
        self.assertEqual(cfg["coverage_timeout"], 120)

    def test_invalid_coverage_run_is_ignored(self):
        self.assertNotIn("coverage_run", policy.parse_gate_like("coverage_run: sometimes\n"))

    def test_defaults_are_read_only(self):
        self.assertEqual(policy.defaults()["coverage_run"], "report")


if __name__ == "__main__":
    unittest.main()
