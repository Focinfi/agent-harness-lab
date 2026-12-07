import tempfile
import unittest
from pathlib import Path

from harness.context import ContextBuilder
from harness.loop import SYSTEM_PROMPT, AgentLoop, LoopConfig
from harness.policy import Policy, PolicyConfig
from harness.scripted import ScriptedModel, oracle_plan
from harness.state import RunStore
from harness.tools import Tool, ToolRegistry, build_default_tools
from harness.trace import Tracer
from harness.types import LLMResponse, ToolCall, Usage

OLD = "def subtract(a, b):\n    # BUG: should be a - b\n    return a + b"
NEW = "def subtract(a, b):\n    return a - b"


class AlwaysTool:
    name = "always"

    def complete(self, messages, tools):
        return LLMResponse(
            final=None,
            tool_calls=[ToolCall(id="c", name="list_dir", arguments={"path": "."})],
            usage=Usage(1, 1),
        )


class CostlyModel:
    name = "costly"

    def complete(self, messages, tools):
        return LLMResponse(
            final=None,
            tool_calls=[ToolCall(id="c", name="list_dir", arguments={"path": "."})],
            usage=Usage(1_000_000, 0),
        )


class TruncatedModel:
    """First answer hits max_tokens, the second one finishes."""

    name = "truncated"

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, messages, tools):
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(
                final="The bug is in subtra",
                tool_calls=[],
                usage=Usage(1, 1),
                finish_reason="length",
            )
        return LLMResponse(
            final="The bug is in subtract().",
            tool_calls=[],
            usage=Usage(1, 1),
            finish_reason="stop",
        )


class AlwaysTruncatedModel:
    name = "always-truncated"

    def complete(self, messages, tools):
        return LLMResponse(
            final="half an answer",
            tool_calls=[],
            usage=Usage(1, 1),
            finish_reason="length",
        )


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        (self.ws / "calculator.py").write_text(
            "def add(a, b):\n    return a + b\n\n\n" + OLD + "\n", encoding="utf-8"
        )
        (self.ws / "tests").mkdir()
        (self.ws / "tests" / "test_calc.py").write_text(
            "import unittest\nfrom calculator import subtract\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_sub(self):\n        self.assertEqual(subtract(5, 3), 2)\n",
            encoding="utf-8",
        )
        self.store = RunStore(self.root / "runs.db")
        self.tracer = Tracer(self.root / "trace.jsonl")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def make_loop(
        self,
        llm,
        mode="auto",
        max_steps=10,
        registry=None,
        terminal=(),
        prices=(0.0, 0.0),
        max_cost=0.0,
    ):
        policy = Policy(PolicyConfig(workspace=self.ws, mode=mode))
        return AgentLoop(
            llm=llm,
            tools=registry or ToolRegistry(build_default_tools()),
            policy=policy,
            store=self.store,
            tracer=self.tracer,
            config=LoopConfig(
                max_steps=max_steps,
                terminal_tools=terminal,
                price_per_million_in=prices[0],
                price_per_million_out=prices[1],
                max_cost_usd=max_cost,
            ),
            builder=ContextBuilder(SYSTEM_PROMPT, budget_tokens=6_000),
        )

    def test_oracle_fixes_the_bug(self):
        loop = self.make_loop(ScriptedModel(oracle_plan("calculator.py", OLD, NEW), name="oracle"))
        state = loop.run("fix the bug", self.ws)
        self.assertEqual(state.status, "done")
        self.assertEqual(state.step, 6)
        self.assertIn("return a - b", (self.ws / "calculator.py").read_text(encoding="utf-8"))
        self.assertIn("Tests pass", state.final or "")
        summary = self.tracer.summary(state.run_id)
        self.assertEqual(summary["tool_calls"], 5)

    def test_denied_write_is_an_observation(self):
        loop = self.make_loop(ScriptedModel(oracle_plan("calculator.py", OLD, NEW), name="oracle"), mode="deny")
        state = loop.run("fix the bug", self.ws)
        self.assertEqual(state.status, "done")
        self.assertIn("blocked", (state.final or "").lower())
        self.assertIn("# BUG", (self.ws / "calculator.py").read_text(encoding="utf-8"))
        summary = self.tracer.summary(state.run_id)
        self.assertGreaterEqual(summary["policy_denials"], 1)

    def test_max_steps_terminates(self):
        loop = self.make_loop(AlwaysTool(), max_steps=3)
        state = loop.run("loop forever", self.ws)
        self.assertEqual(state.status, "max_steps")
        self.assertEqual(state.step, 3)

    def test_checkpoint_is_persisted(self):
        loop = self.make_loop(ScriptedModel(oracle_plan("calculator.py", OLD, NEW), name="oracle"))
        state = loop.run("fix the bug", self.ws)
        loaded = self.store.load(state.run_id)
        self.assertEqual(loaded.status, "done")
        self.assertEqual(len(loaded.messages), 11)  # 6 assistant + 5 tool messages

    def test_resume_of_finished_run_is_a_noop(self):
        loop = self.make_loop(ScriptedModel(oracle_plan("calculator.py", OLD, NEW), name="oracle"))
        state = loop.run("fix the bug", self.ws)
        again = loop.run(state.task, self.ws, run_id=state.run_id, resume=True)
        self.assertEqual(again.step, state.step)

    def test_truncated_final_is_not_a_completion(self):
        loop = self.make_loop(TruncatedModel())
        state = loop.run("explain the bug", self.ws)
        self.assertEqual(state.status, "done")
        self.assertEqual(state.step, 2)
        self.assertIn("subtract()", state.final or "")
        kinds = [r["kind"] for r in self.tracer.read(state.run_id)]
        self.assertEqual(kinds.count("truncated_final"), 1)

    def test_endless_truncation_hits_max_steps_instead_of_lying(self):
        loop = self.make_loop(AlwaysTruncatedModel(), max_steps=3)
        state = loop.run("never finishes", self.ws)
        self.assertEqual(state.status, "max_steps")
        self.assertIsNone(state.final)

    def test_budget_stops_before_running_tools(self):
        loop = self.make_loop(CostlyModel(), max_steps=5, prices=(1.0, 0.0), max_cost=0.5)
        state = loop.run("too expensive", self.ws)
        self.assertEqual(state.status, "budget_exceeded")
        self.assertEqual(state.step, 1)
        summary = self.tracer.summary(state.run_id)
        self.assertEqual(summary["tool_calls"], 0)
        self.assertGreaterEqual(state.meta["cost_usd"], 0.5)

    def test_terminal_tool_ends_the_run(self):
        registry = ToolRegistry(
            [
                Tool(
                    name="submit",
                    description="submit the final payload",
                    parameters={
                        "type": "object",
                        "properties": {"value": {"type": "string"}},
                        "required": ["value"],
                    },
                    handler=lambda args, ctx: args["value"],
                    risk="read",
                )
            ]
        )

        def plan(index, messages):
            if index == 0:
                return None, [ToolCall(id="c", name="submit", arguments={"value": "done"})]
            return "should not reach here", []

        loop = self.make_loop(
            ScriptedModel(plan, name="scripted:terminal"),
            registry=registry,
            terminal=("submit",),
        )
        state = loop.run("finish", self.ws)
        self.assertEqual(state.status, "done")
        self.assertEqual(state.step, 1)
        self.assertEqual(state.final, "done")
