import tempfile
import unittest
from pathlib import Path

from harness.tools import ToolContext, ToolRegistry
from harness.types import ToolCall
from labs.lab1_tool.exercise import build_count_lines_tool


class CountLinesLabTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        (self.workspace / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
        self.registry = ToolRegistry([build_count_lines_tool()])
        self.ctx = ToolContext(workspace=self.workspace)

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, arguments):
        return self.registry.call(
            ToolCall(id="c1", name="count_lines", arguments=arguments), self.ctx
        )

    def test_counts_lines(self):
        result = self.call({"path": "a.txt"})
        self.assertTrue(result.ok, result.content)
        self.assertIn("3", result.content)

    def test_missing_file(self):
        result = self.call({"path": "nope.txt"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "not_found")

    def test_path_is_required(self):
        result = self.call({})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "invalid_arguments")


if __name__ == "__main__":
    unittest.main()
