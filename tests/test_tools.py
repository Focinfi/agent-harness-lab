import tempfile
import unittest
from pathlib import Path

from harness.tools import (
    ToolContext,
    ToolError,
    ToolRegistry,
    build_default_tools,
    safe_path,
)
from harness.types import ToolCall


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / "hello.txt").write_text("line one\nline two\n", encoding="utf-8")
        (self.ws / "dup.txt").write_text("x\nx\n", encoding="utf-8")
        (self.ws / "big.txt").write_text("a" * 50_000, encoding="utf-8")
        self.registry = ToolRegistry(build_default_tools())
        self.ctx = ToolContext(workspace=self.ws, run_id="test", step=1)

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, name, arguments):
        return self.registry.call(ToolCall(id="c1", name=name, arguments=arguments), self.ctx)

    def test_read_file_numbers_lines(self):
        result = self.call("read_file", {"path": "hello.txt"})
        self.assertTrue(result.ok)
        self.assertIn("1| line one", result.content)

    def test_read_file_pages_large_files(self):
        (self.ws / "many.txt").write_text(
            "\n".join(f"line {i}" for i in range(1, 301)), encoding="utf-8"
        )
        first = self.call("read_file", {"path": "many.txt"})
        self.assertIn("lines 1-200 of 300", first.content)
        self.assertIn("start_line/end_line", first.content)

        paged = self.call("read_file", {"path": "many.txt", "start_line": 250, "end_line": 252})
        self.assertIn("lines 250-252 of 300", paged.content)
        self.assertIn("line 250", paged.content)
        self.assertNotIn("line 249", paged.content)

        out = self.call("read_file", {"path": "many.txt", "start_line": 999})
        self.assertFalse(out.ok)
        self.assertEqual(out.error_code, "range_out_of_bounds")

    def test_read_outside_workspace_denied(self):
        with self.assertRaises(ToolError):
            safe_path(self.ws, "../escape.txt")

    def test_read_missing_file(self):
        result = self.call("read_file", {"path": "nope.txt"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "not_found")

    def test_replace_not_found(self):
        result = self.call("replace_in_file", {"path": "hello.txt", "old": "zzz", "new": "y"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "patch_not_found")

    def test_replace_ambiguous(self):
        result = self.call("replace_in_file", {"path": "dup.txt", "old": "x", "new": "y"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "patch_ambiguous")

    def test_replace_success(self):
        result = self.call("replace_in_file", {"path": "hello.txt", "old": "one", "new": "1"})
        self.assertTrue(result.ok)
        self.assertIn("line 1", (self.ws / "hello.txt").read_text(encoding="utf-8"))

    def test_unknown_tool_lists_available(self):
        result = self.call("nope", {})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "unknown_tool")
        self.assertIn("read_file", result.content)

    def test_invalid_arguments_do_not_reach_handler(self):
        result = self.call("read_file", {})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "invalid_arguments")

    def test_large_output_is_truncated(self):
        result = self.call("read_file", {"path": "big.txt"})
        self.assertTrue(result.ok)
        self.assertTrue(result.truncated)
        self.assertLess(len(result.content), 9_000)

    def test_pytest_missing_gets_a_clear_hint(self):
        import importlib.util

        if importlib.util.find_spec("pytest") is not None:
            self.skipTest("pytest is installed")
        result = self.call("run_tests", {"command": "python -m pytest -q"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "dependency_missing")
        self.assertIn("unittest", result.content)

    def test_search_text(self):
        (self.ws / "pkg").mkdir()
        (self.ws / "pkg" / "a.py").write_text("from x import to_cents\n", encoding="utf-8")
        (self.ws / "pkg" / "b.py").write_text("value = to_cents(1)\n", encoding="utf-8")
        (self.ws / "note.txt").write_text("to_cents\n", encoding="utf-8")
        result = self.call("search_text", {"query": "to_cents"})
        self.assertTrue(result.ok)
        self.assertIn("pkg/a.py:1", result.content)
        self.assertIn("2 match", result.content)
        bad = self.call("search_text", {"query": "["})
        self.assertFalse(bad.ok)
        self.assertEqual(bad.error_code, "invalid_regex")

    def test_write_and_run_tests(self):
        self.call("write_file", {"path": "pkg.py", "content": "VALUE = 1\n"})
        self.assertTrue((self.ws / "pkg.py").exists())
        result = self.call("run_tests", {"command": "python -m unittest discover -s tests -q"})
        # No tests directory: the command still runs and reports a non-zero code.
        self.assertIn("exit_code=", result.content)
        bad = self.call("run_tests", {"command": "python -c \"print(1)\""})
        self.assertFalse(bad.ok)
        self.assertEqual(bad.error_code, "command_not_allowed")

    def test_shell_chaining_cannot_pass_the_allowlist(self):
        # A string-prefix check used to accept this: the command starts with
        # "python -m unittest". The structural parser sees the module token
        # "unittest;" and rejects it before anything runs.
        result = self.call("run_tests", {"command": "python -m unittest; echo pwned"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "command_not_allowed")
        self.assertIn("unittest;", result.content)

    def test_other_binaries_are_rejected(self):
        result = self.call("run_tests", {"command": "bash -c \"rm -rf /\""})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "command_not_allowed")
