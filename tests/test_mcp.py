import json
import sys
import tempfile
import unittest
from pathlib import Path

from harness.context import ContextBuilder
from harness.loop import SYSTEM_PROMPT, AgentLoop, LoopConfig
from harness.mcp import MCPClient, MCPError, register_mcp_tools
from harness.mcp.client import command_from_string
from harness.policy import Policy, PolicyConfig
from harness.scripted import ScriptedModel
from harness.state import RunStore
from harness.tools import ToolContext, ToolRegistry, build_default_tools
from harness.trace import Tracer
from harness.types import ToolCall

REPO = Path(__file__).resolve().parent.parent
DATA = REPO / "examples" / "chain_data" / "alerts.json"


class MCPTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.workspace = Path(cls.tmp.name)
        cls.client = MCPClient(
            [sys.executable, "-m", "harness.mcp.server", "--data", str(DATA)],
            cwd=REPO,
        )
        cls.client.start()

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        cls.tmp.cleanup()

    def test_initialize_and_tools(self):
        self.assertEqual(self.client.server_info.get("name"), "chain-data")
        names = {tool["name"] for tool in self.client.list_tools()}
        self.assertEqual(
            names,
            {"list_alerts", "get_alert", "get_transaction", "search_transactions", "account_profile"},
        )

    def test_call_tool_returns_json(self):
        alerts = json.loads(self.client.call_tool("list_alerts", {"status": "open"}))
        self.assertEqual({item["id"] for item in alerts}, {"alert_001", "alert_002", "alert_003"})

    def test_get_alert_includes_evidence(self):
        payload = json.loads(self.client.call_tool("get_alert", {"alert_id": "alert_001"}))
        self.assertEqual(payload["alert"]["rule"], "large_transfer")
        self.assertEqual(payload["transaction"]["hash"], "0x8f3a1c")
        self.assertEqual(payload["account"]["id"], "acct_1001")

    def test_unknown_tool_raises(self):
        with self.assertRaises(MCPError):
            self.client.call_tool("drop_database", {})

    def test_bad_arguments_are_reported_as_tool_errors(self):
        with self.assertRaises(MCPError) as ctx:
            self.client.call_tool("get_alert", {})
        self.assertIn("KeyError", str(ctx.exception))

    def test_register_and_call_through_registry(self):
        registry = ToolRegistry(build_default_tools())
        added = register_mcp_tools(registry, self.client)
        self.assertIn("mcp_get_alert", added)
        result = registry.call(
            ToolCall(id="c1", name="mcp_get_alert", arguments={"alert_id": "alert_002"}),
            ToolContext(workspace=self.workspace),
        )
        self.assertTrue(result.ok)
        self.assertIn("structuring", result.content)

    def test_policy_treats_remote_read_tools_as_read(self):
        registry = ToolRegistry(build_default_tools())
        register_mcp_tools(registry, self.client)
        policy = Policy(PolicyConfig(workspace=self.workspace, mode="ask"))
        decision = policy.decide(registry.get("mcp_list_alerts"), {"status": "open"})
        self.assertEqual(decision.level, "allow")

    def test_agent_loop_with_mcp_tools(self):
        registry = ToolRegistry(build_default_tools())
        register_mcp_tools(registry, self.client)

        def plan(index, messages):
            if index == 0:
                return None, [ToolCall(id="c1", name="mcp_list_alerts", arguments={"status": "open"})]
            if index == 1:
                return None, [ToolCall(id="c2", name="mcp_get_alert", arguments={"alert_id": "alert_001"})]
            return "alert_001 is a high-severity large transfer.", []

        store = RunStore(self.workspace / "state.db")
        tracer = Tracer(self.workspace / "trace.jsonl")
        try:
            loop = AgentLoop(
                llm=ScriptedModel(plan, name="scripted:mcp"),
                tools=registry,
                policy=Policy(PolicyConfig(workspace=self.workspace, mode="auto")),
                store=store,
                tracer=tracer,
                config=LoopConfig(max_steps=6),
                builder=ContextBuilder(SYSTEM_PROMPT, budget_tokens=6_000),
            )
            state = loop.run("investigate open alerts", self.workspace)
            summary = tracer.summary(state.run_id)
        finally:
            store.close()
        self.assertEqual(state.status, "done")
        self.assertEqual(summary["tool_calls"], 2)
        self.assertIn("mcp_get_alert", summary["tools"])

    def test_command_from_string_replaces_python(self):
        parts = command_from_string("python -m harness.mcp.server --data x.json")
        self.assertEqual(parts[0], sys.executable)

    def test_start_fails_cleanly_when_server_never_answers(self):
        client = MCPClient(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            timeout_s=0.5,
        )
        try:
            with self.assertRaises(MCPError):
                client.start()
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()
