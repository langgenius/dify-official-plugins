"""Check the same command GitHub runs for the final check."""

import os
import subprocess
import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/plugin-ci.yaml"


class Gate(unittest.TestCase):
    def test_decision(self):
        gate = yaml.safe_load(WORKFLOW.read_text())["jobs"]["result"]["steps"][-1][
            "run"
        ]
        cases = [
            ("failure", "", "skipped", "false", False),
            ("skipped", "0", "skipped", "false", False),
            ("success", "", "skipped", "false", False),
            ("success", "0", "skipped", "false", True),
            ("success", "274", "skipped", "true", True),
            ("success", "34", "skipped", "false", False),
            ("success", "34", "cancelled", "false", False),
            ("success", "34", "failure", "false", False),
            ("success", "34", "success", "false", True),
        ]
        for plan, count, checks, draft, ok in cases:
            with self.subTest(plan=plan, count=count, checks=checks, draft=draft):
                result = subprocess.run(
                    gate.split(),
                    env=dict(
                        os.environ, PLAN=plan, COUNT=count, CHECKS=checks, DRAFT=draft
                    ),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode == 0, ok, result.stderr)
