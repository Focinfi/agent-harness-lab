import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from harness.context import ContextBuilder
from harness.llm import LLMError, OpenAICompatClient
from harness.loop import SYSTEM_PROMPT, AgentLoop, LoopConfig
from harness.policy import Policy, PolicyConfig
from harness.state import RunStore
from harness.tools import ToolRegistry, build_default_tools
from harness.trace import Tracer


def completion(content=None, tool_calls=None, finish="stop", reasoning=None):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = [
            {
                "id": call["id"],
                "type": "function",
                "function": {
                    "name": call["name"],
                    "arguments": json.dumps(call.get("arguments", {})),
                },
            }
            for call in tool_calls
        ]
    if reasoning:
        message["reasoning_content"] = reasoning
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": "mock",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    responses: list[tuple[int, dict]] = []
    requests: list[dict] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        _Handler.requests.append(body)
        status, payload = _Handler.responses.pop(0)
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class MockServer:
    def __init__(self, responses):
        _Handler.responses = list(responses)
        _Handler.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    @property
    def requests(self):
        return _Handler.requests


class LLMHttpTest(unittest.TestCase):
    def test_parses_tool_calls_and_usage(self):
        response = completion(
            tool_calls=[{"id": "call_1", "name": "read_file", "arguments": {"path": "a.txt"}}],
            finish="tool_calls",
        )
        with MockServer([(200, response)]) as server:
            client = OpenAICompatClient(base_url=server.base_url, api_key="test", model="mock")
            result = client.complete([{"role": "user", "content": "hi"}], [])
        self.assertEqual(result.tool_calls[0].name, "read_file")
        self.assertEqual(result.tool_calls[0].arguments, {"path": "a.txt"})
        self.assertEqual(result.usage.tokens_in, 10)
        self.assertEqual(result.finish_reason, "tool_calls")

    def test_full_loop_over_http(self):
        first = completion(
            tool_calls=[{"id": "call_1", "name": "read_file", "arguments": {"path": "a.txt"}}],
            finish="tool_calls",
        )
        second = completion(content="The file says hello. Done.")
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "a.txt").write_text("hello", encoding="utf-8")
            store = RunStore(workspace / "state.db")
            tracer = Tracer(workspace / "trace.jsonl")
            with MockServer([(200, first), (200, second)]) as server:
                client = OpenAICompatClient(base_url=server.base_url, api_key="test", model="mock")
                loop = AgentLoop(
                    llm=client,
                    tools=ToolRegistry(build_default_tools()),
                    policy=Policy(PolicyConfig(workspace=workspace, mode="auto")),
                    store=store,
                    tracer=tracer,
                    config=LoopConfig(max_steps=5),
                    builder=ContextBuilder(SYSTEM_PROMPT, budget_tokens=4_000),
                )
                state = loop.run("read a.txt", workspace)
                requests = server.requests
            store.close()
        self.assertEqual(state.status, "done")
        self.assertEqual(state.step, 2)
        self.assertIn("hello", state.final or "")
        self.assertEqual(requests[1]["messages"][-1]["role"], "tool")

    def test_usage_parses_cache_tokens(self):
        response = completion(content="ok")
        response["usage"].update(
            {"prompt_cache_hit_tokens": 80, "prompt_cache_miss_tokens": 20}
        )
        with MockServer([(200, response)]) as server:
            client = OpenAICompatClient(base_url=server.base_url, api_key="test", model="mock")
            result = client.complete([{"role": "user", "content": "hi"}], [])
        self.assertEqual(result.usage.cache_hit_tokens, 80)
        self.assertEqual(result.usage.cache_miss_tokens, 20)

    def test_empty_tool_arguments_become_empty_object(self):
        response = completion(tool_calls=[{"id": "c", "name": "list_dir", "arguments": {}}])
        response["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = ""
        with MockServer([(200, response)]) as server:
            client = OpenAICompatClient(base_url=server.base_url, api_key="test", model="mock")
            result = client.complete([{"role": "user", "content": "hi"}], [])
        self.assertEqual(result.tool_calls[0].arguments, {})

    def test_401_is_not_retried(self):
        with MockServer([(401, {"error": {"message": "bad key"}})]) as server:
            client = OpenAICompatClient(
                base_url=server.base_url, api_key="test", model="mock", retries=0
            )
            with self.assertRaises(LLMError) as ctx:
                client.complete([{"role": "user", "content": "hi"}], [])
        self.assertEqual(ctx.exception.status, 401)
        self.assertIn("HTTP 401", str(ctx.exception))

    def test_429_is_retried(self):
        ok = completion(content="recovered")
        with MockServer([(429, {"error": {"message": "slow down"}}), (200, ok)]) as server:
            client = OpenAICompatClient(
                base_url=server.base_url,
                api_key="test",
                model="mock",
                retries=1,
                retry_backoff=0,
            )
            result = client.complete([{"role": "user", "content": "hi"}], [])
            self.assertEqual(len(server.requests), 2)
        self.assertEqual(result.final, "recovered")

    def test_deepseek_thinking_flag_and_reasoning_replay(self):
        ok = completion(content="ok")
        with MockServer([(200, ok)]) as server:
            client = OpenAICompatClient(
                base_url=server.base_url,
                api_key="test",
                model="deepseek-flash",
                provider="deepseek",
                thinking="enabled",
            )
            history = [
                {"role": "user", "content": "task"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"id": "c1", "name": "read_file", "arguments": {"path": "a"}}],
                    "reasoning_content": "I should read the file first.",
                },
                {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            ]
            client.complete(history, [{"name": "read_file", "description": "", "parameters": {}}])
            body = server.requests[0]
        self.assertEqual(body["thinking"], {"type": "enabled"})
        self.assertEqual(body["messages"][1]["reasoning_content"], "I should read the file first.")
        self.assertNotIn("temperature", body)

    def test_openai_provider_does_not_send_reasoning(self):
        ok = completion(content="ok")
        with MockServer([(200, ok)]) as server:
            client = OpenAICompatClient(
                base_url=server.base_url, api_key="test", model="gpt", provider="openai"
            )
            history = [
                {"role": "user", "content": "task"},
                {
                    "role": "assistant",
                    "content": "hi",
                    "reasoning_content": "secret chain",
                },
            ]
            client.complete(history, [])
            body = server.requests[0]
        self.assertNotIn("reasoning_content", body["messages"][1])
        self.assertIn("temperature", body)
