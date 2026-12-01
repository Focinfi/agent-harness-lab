import tempfile
import unittest
from pathlib import Path

from harness.state import RunStore, new_run_id


class StateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = RunStore(Path(self.tmp.name) / "runs.db")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_roundtrip(self):
        state = self.store.create("task", Path(self.tmp.name), "scripted")
        state.messages.append({"role": "assistant", "content": "hi", "tool_calls": []})
        state.step = 1
        self.store.save(state)

        loaded = self.store.load(state.run_id)
        self.assertEqual(loaded.step, 1)
        self.assertEqual(loaded.messages[0]["content"], "hi")

    def test_list_and_ids(self):
        a = self.store.create("a", Path(self.tmp.name), "m")
        b = self.store.create("b", Path(self.tmp.name), "m")
        self.assertNotEqual(a.run_id, b.run_id)
        rows = self.store.list()
        self.assertEqual(len(rows), 2)

    def test_missing_run_raises(self):
        with self.assertRaises(KeyError):
            self.store.load("run-missing")

    def test_run_id_format(self):
        self.assertTrue(new_run_id().startswith("run-"))
