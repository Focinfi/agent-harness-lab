import unittest

from harness.context import ContextBuilder, estimate_tokens


def assistant(content="", calls=None):
    return {"role": "assistant", "content": content, "tool_calls": calls or []}


def tool(name="read_file", content="ok", ok=True):
    return {"role": "tool", "tool_call_id": "c1", "name": name, "content": content, "ok": ok}


class ContextTest(unittest.TestCase):
    def build_history(self, turns=12):
        history = []
        for i in range(turns):
            history.append(assistant(calls=[{"id": f"c{i}", "name": "read_file", "arguments": {"path": f"f{i}"}}]))
            history.append(tool(content="x" * 2_000))
        return history

    def test_always_keeps_system_and_task(self):
        builder = ContextBuilder("SYS", budget_tokens=500, keep_last_turns=2)
        result = builder.build("TASK", self.build_history(6))
        self.assertEqual(result.messages[0]["role"], "system")
        self.assertEqual(result.messages[1]["content"], "TASK")
        self.assertTrue(result.stats.compacted)

    def test_does_not_split_tool_pairs(self):
        builder = ContextBuilder("SYS", budget_tokens=5_000, keep_last_turns=8)
        result = builder.build("TASK", self.build_history(5))
        last_assistant = None
        for message in result.messages:
            if message["role"] == "assistant":
                last_assistant = message
            elif message["role"] == "tool":
                self.assertIsNotNone(last_assistant, "tool message without a preceding assistant")

    def test_budget_is_respected(self):
        builder = ContextBuilder("SYS", budget_tokens=1_500, keep_last_turns=10)
        result = builder.build("TASK", self.build_history(10))
        self.assertLessEqual(result.stats.after_tokens, 2_200)

    def test_tool_output_is_truncated(self):
        history = [assistant(calls=[{"id": "c1", "name": "read_file", "arguments": {}}]), tool(content="y" * 10_000)]
        builder = ContextBuilder("SYS", budget_tokens=20_000, tool_result_chars=500)
        result = builder.build("TASK", history)
        tool_messages = [m for m in result.messages if m["role"] == "tool"]
        self.assertLess(len(tool_messages[0]["content"]), 700)
        self.assertEqual(result.stats.truncated_results, 1)

    def test_estimate_tokens_cjk(self):
        self.assertGreater(estimate_tokens("中文中文中文"), estimate_tokens("abcdefgh"))
