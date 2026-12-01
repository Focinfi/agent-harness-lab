import tempfile
import unittest
from pathlib import Path

from harness.policy import PolicyConfig
from harness.tools import build_default_tools
from labs.lab2_policy.exercise import SizeLimitedPolicy


class SizeLimitLabTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        tools = {tool.name: tool for tool in build_default_tools()}
        self.write = tools["write_file"]
        self.read = tools["read_file"]
        self.policy = SizeLimitedPolicy(
            PolicyConfig(workspace=self.workspace, mode="auto"), max_bytes=10
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_small_write_allowed(self):
        decision = self.policy.decide(self.write, {"path": "a.txt", "content": "hello"})
        self.assertEqual(decision.level, "allow")

    def test_large_write_denied(self):
        decision = self.policy.decide(
            self.write, {"path": "a.txt", "content": "x" * 20}
        )
        self.assertEqual(decision.level, "deny")

    def test_read_not_affected(self):
        decision = self.policy.decide(self.read, {"path": "a.txt"})
        self.assertEqual(decision.level, "allow")


if __name__ == "__main__":
    unittest.main()
