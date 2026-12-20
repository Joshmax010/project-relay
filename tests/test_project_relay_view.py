"""Run the project-relay-view summary test in Node."""
import shutil
import subprocess
import unittest
from pathlib import Path


class TestProjectRelayView(unittest.TestCase):
    def test_build_project_view(self):
        if not shutil.which("node"):
            self.skipTest("node not installed")
        repo = Path(__file__).resolve().parents[1]
        proc = subprocess.run(["node", str(repo / "tests" / "test_project_relay_view.mjs")],
                              capture_output=True, text=True)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
