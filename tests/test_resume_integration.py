import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from harness.state import RunStore

REPO = Path(__file__).resolve().parent.parent


def run_cli(args, cwd=REPO):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "harness", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=120,
    )


class ResumeIntegrationTest(unittest.TestCase):
    def test_hard_kill_then_resume(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp) / "state"
            crashed = run_cli(
                ["demo", "--yes", "--crash-at", "3", "--root", str(root)]
            )
            self.assertEqual(crashed.returncode, 137, crashed.stderr)

            store = RunStore(root / "runs.db")
            runs = store.list(1)
            self.assertEqual(len(runs), 1)
            run_id = runs[0]["run_id"]
            state = store.load(run_id)
            self.assertEqual(state.status, "running")
            self.assertEqual(state.step, 3)
            self.assertEqual(len(state.messages), 6)  # 3 assistant + 3 tool messages
            store.close()

            resumed = run_cli(
                ["resume", run_id, "--yes", "--scripted", "--root", str(root)]
            )
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertIn("status     : done", resumed.stdout)
            self.assertIn("tests: PASS", resumed.stdout)

            store = RunStore(root / "runs.db")
            try:
                final = store.load(run_id)
                self.assertEqual(final.status, "done")
                self.assertEqual(final.step, 6)
                self.assertEqual(len(final.messages), 11)
            finally:
                store.close()
