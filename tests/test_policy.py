import tempfile
import unittest
from pathlib import Path

from harness.policy import AuditLog, Policy, PolicyConfig
from harness.tools import build_default_tools


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        self.tools = {t.name: t for t in build_default_tools()}

    def tearDown(self):
        self.tmp.cleanup()

    def policy(self, mode="ask", approver=None, **kwargs):
        return Policy(PolicyConfig(workspace=self.ws, mode=mode, **kwargs), approver=approver)

    def test_read_allowed(self):
        decision = self.policy().decide(self.tools["read_file"], {"path": "a.txt"})
        self.assertEqual(decision.level, "allow")

    def test_write_requires_approval(self):
        decision = self.policy().decide(self.tools["write_file"], {"path": "a.txt", "content": "x"})
        self.assertEqual(decision.level, "approval")

    def test_auto_mode_allows_write(self):
        decision = self.policy(mode="auto").decide(self.tools["write_file"], {"path": "a.txt", "content": "x"})
        self.assertEqual(decision.level, "allow")

    def test_deny_mode_blocks_write(self):
        decision = self.policy(mode="deny").decide(self.tools["write_file"], {"path": "a.txt", "content": "x"})
        self.assertEqual(decision.level, "deny")

    def test_path_escape_denied(self):
        decision = self.policy(mode="auto").decide(self.tools["read_file"], {"path": "../../etc/passwd"})
        self.assertEqual(decision.level, "deny")
        self.assertIn("outside", decision.reason)

    def test_secret_file_denied(self):
        decision = self.policy(mode="auto").decide(self.tools["read_file"], {"path": ".env"})
        self.assertEqual(decision.level, "deny")

    def test_exec_allowlist(self):
        decision = self.policy(mode="auto").decide(self.tools["run_tests"], {"command": "rm -rf /"})
        self.assertEqual(decision.level, "deny")
        ok = self.policy(mode="auto").decide(self.tools["run_tests"], {"command": "python -m unittest"})
        self.assertEqual(ok.level, "allow")

    def test_exec_chaining_is_denied(self):
        decision = self.policy(mode="auto").decide(
            self.tools["run_tests"], {"command": "python -m unittest; echo pwned"}
        )
        self.assertEqual(decision.level, "deny")
        self.assertIn("not allowed", decision.reason)

    def test_module_allowlist_is_configurable_without_drift(self):
        policy = self.policy(mode="auto", allowed_modules=("pytest",))
        ok = policy.decide(self.tools["run_tests"], {"command": "python -m pytest -q"})
        denied = policy.decide(self.tools["run_tests"], {"command": "python -m unittest"})
        self.assertEqual(ok.level, "allow")
        self.assertEqual(denied.level, "deny")

    def test_write_denied_patterns_block_tests(self):
        policy = self.policy(mode="auto", deny_write_patterns=("tests/*",))
        write = policy.decide(self.tools["write_file"], {"path": "tests/test_x.py", "content": "x"})
        read = policy.decide(self.tools["read_file"], {"path": "tests/test_x.py"})
        self.assertEqual(write.level, "deny")
        self.assertEqual(read.level, "allow")

    def test_allowed_tools_filter(self):
        policy = self.policy(mode="auto", allowed_tools=("read_file",))
        decision = policy.decide(self.tools["write_file"], {"path": "a.txt", "content": "x"})
        self.assertEqual(decision.level, "deny")

    def test_decision_log_and_audit_log(self):
        policy = self.policy(mode="auto")
        decision = policy.decide(self.tools["read_file"], {"path": "a.txt"})
        policy.record("run-1", 1, "read_file", decision)
        self.assertEqual(policy.events[0]["decision"], "allow")

        audit = AuditLog(self.ws / "audit.jsonl")
        audit.write({"run_id": "run-1", "step": 1, "tool": "read_file", "ok": True})
        self.assertTrue((self.ws / "audit.jsonl").exists())
        self.assertIn("read_file", (self.ws / "audit.jsonl").read_text(encoding="utf-8"))
