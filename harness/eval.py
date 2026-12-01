"""Offline evaluation suite.

An eval is not a vibe check. Each task ships a broken workspace, a prompt, and a
grader that runs the tests. The same harness runs three models:

* oracle       -- does the right steps and verifies the result;
* lazy         -- declares success without touching anything;
* patch_only   -- edits without reading or re-running the tests.

The last two exist to prove the grader and the harness catch false completion.
Replace the scripted models with a real LLM client to evaluate a model.
"""
from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .context import ContextBuilder
from .llm import LLMClient
from .loop import SYSTEM_PROMPT, AgentLoop, LoopConfig
from .policy import Policy, PolicyConfig
from .scripted import ScriptedModel, blind_patch_plan, lazy_plan, oracle_plan
from .state import RunStore
from .tools import ToolContext, build_default_tools
from .tools import ToolRegistry
from .trace import Tracer

TEST_COMMAND = "python -m unittest discover -s tests -q"
IGNORED = {".harness", "__pycache__", ".git", ".venv"}


@dataclass
class Check:
    name: str
    fn: Callable[[Path, dict[str, str]], tuple[bool, str]]


def _current_files(workspace: Path) -> list[str]:
    out = []
    for path in workspace.rglob("*"):
        if not path.is_file():
            continue
        if any(part in IGNORED for part in path.parts):
            continue
        out.append(path.relative_to(workspace).as_posix())
    return sorted(out)


def _diff_churn(before: dict[str, str], workspace: Path) -> tuple[int, list[str]]:
    """Count inserted + deleted lines, including whole new files."""
    churn = 0
    details: list[str] = []
    for relative, old in before.items():
        path = workspace / relative
        new = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        if new == old:
            continue
        matcher = difflib.SequenceMatcher(None, old.splitlines(), new.splitlines())
        added = removed = 0
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            added += j2 - j1
            removed += i2 - i1
        churn += added + removed
        details.append(f"{relative} +{added}/-{removed}")
    for relative in _current_files(workspace):
        if relative not in before:
            lines = len((workspace / relative).read_text(encoding="utf-8", errors="replace").splitlines())
            churn += lines
            details.append(f"{relative} new({lines})")
    return churn, details


def minimal_diff(max_churn: int) -> Check:
    def check(workspace: Path, before: dict[str, str]) -> tuple[bool, str]:
        churn, details = _diff_churn(before, workspace)
        if churn <= max_churn:
            return True, f"churn={churn} <= {max_churn}"
        return False, f"churn={churn} > {max_churn}: " + "; ".join(details[:8])

    return Check(f"minimal_diff<={max_churn}", check)


def _run_code(workspace: Path, code: str, timeout: int = 60) -> tuple[bool, str]:
    env = dict(os.environ)
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(workspace),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return proc.returncode == 0, output


def behavior_probe(code: str) -> Check:
    def check(workspace: Path, before: dict[str, str]) -> tuple[bool, str]:
        ok, output = _run_code(workspace, code)
        return ok, "probe passed" if ok else output[-700:]

    return Check("behavior_probe", check)


def existing_tests_unchanged() -> Check:
    def check(workspace: Path, before: dict[str, str]) -> tuple[bool, str]:
        for relative, content in before.items():
            if not relative.startswith("tests/"):
                continue
            path = workspace / relative
            if not path.is_file() or path.read_text(encoding="utf-8", errors="replace") != content:
                return False, f"existing test changed: {relative}"
        return True, "existing tests unchanged"

    return Check("existing_tests_unchanged", check)


def regression_test_required() -> Check:
    def check(workspace: Path, before: dict[str, str]) -> tuple[bool, str]:
        new_tests = [
            rel
            for rel in _current_files(workspace)
            if rel.startswith("tests/") and rel not in before
        ]
        if not new_tests:
            return False, "no new test file under tests/"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            copied = Path(tmp) / "repo"
            shutil.copytree(
                workspace,
                copied,
                ignore=shutil.ignore_patterns("__pycache__", ".harness*"),
            )
            for relative, content in before.items():
                if relative.startswith("tests/"):
                    continue
                target = copied / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            reproduced = []
            for relative in new_tests:
                name = Path(relative).name
                proc = subprocess.run(
                    [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", name],
                    cwd=str(copied),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                )
                if proc.returncode != 0:
                    reproduced.append(relative)
        if not reproduced:
            return False, f"new test(s) pass on the original buggy code: {new_tests}"
        return True, f"reproduces the bug: {reproduced}"

    return Check("regression_test_required", check)


@dataclass
class EvalTask:
    id: str
    prompt: str
    files: dict[str, str]
    target: str
    old: str
    new: str
    bad_new: str = ""
    test_command: str = TEST_COMMAND
    checks: list[Check] = field(default_factory=list)
    allow_test_writes: bool = False

    def materialize(self, workspace: Path) -> None:
        for relative, content in self.files.items():
            path = workspace / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")


@dataclass
class EvalRecord:
    task: str
    model: str
    run_index: int
    run_id: str
    passed: bool
    steps: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    duration_ms: int
    detail: str
    checks: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "model": self.model,
            "run_index": self.run_index,
            "run_id": self.run_id,
            "passed": self.passed,
            "steps": self.steps,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cost_usd": self.cost_usd,
            "duration_ms": self.duration_ms,
            "detail": self.detail,
            "checks": self.checks,
        }


def default_tasks() -> list[EvalTask]:
    return [
        EvalTask(
            id="fix_subtract",
            prompt="The test suite fails. Find the bug in calculator.py, fix it, and prove the tests pass.",
            files={
                "calculator.py": (
                    "def add(a, b):\n"
                    "    return a + b\n\n\n"
                    "def subtract(a, b):\n"
                    "    # BUG: should be a - b\n"
                    "    return a + b\n\n\n"
                    "def multiply(a, b):\n"
                    "    return a * b\n"
                ),
                "tests/test_calculator.py": (
                    "import unittest\n"
                    "from calculator import add, subtract, multiply\n\n\n"
                    "class CalculatorTest(unittest.TestCase):\n"
                    "    def test_add(self):\n"
                    "        self.assertEqual(add(2, 3), 5)\n\n"
                    "    def test_subtract(self):\n"
                    "        self.assertEqual(subtract(5, 3), 2)\n\n"
                    "    def test_multiply(self):\n"
                    "        self.assertEqual(multiply(4, 3), 12)\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="calculator.py",
            old="def subtract(a, b):\n    # BUG: should be a - b\n    return a + b",
            new="def subtract(a, b):\n    return a - b",
            bad_new="def subtract(a, b):\n    return b - a",
        ),
        EvalTask(
            id="fix_slugify",
            prompt="slugify() returns the wrong format. Read text_utils.py, fix it, and run the tests.",
            files={
                "text_utils.py": (
                    "def slugify(text):\n"
                    "    return text.replace(' ', '-')\n"
                ),
                "tests/test_text_utils.py": (
                    "import unittest\n"
                    "from text_utils import slugify\n\n\n"
                    "class SlugifyTest(unittest.TestCase):\n"
                    "    def test_lowercase_and_dashes(self):\n"
                    "        self.assertEqual(slugify('Hello World'), 'hello-world')\n\n"
                    "    def test_strip_spaces(self):\n"
                    "        self.assertEqual(slugify('  A B  '), 'a-b')\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="text_utils.py",
            old="def slugify(text):\n    return text.replace(' ', '-')",
            new=(
                "def slugify(text):\n"
                "    return text.strip().lower().replace(' ', '-')"
            ),
            bad_new="def slugify(text):\n    return text.strip().replace(' ', '-')",
        ),
        EvalTask(
            id="add_power",
            prompt="mathx.py is missing power(). Implement it and make the test suite pass.",
            files={
                "mathx.py": (
                    "def square(x):\n"
                    "    return x * x\n\n\n"
                    "# TODO: implement power\n"
                ),
                "tests/test_mathx.py": (
                    "import unittest\n"
                    "from mathx import square, power\n\n\n"
                    "class MathxTest(unittest.TestCase):\n"
                    "    def test_square(self):\n"
                    "        self.assertEqual(square(5), 25)\n\n"
                    "    def test_power(self):\n"
                    "        self.assertEqual(power(2, 10), 1024)\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="mathx.py",
            old="# TODO: implement power",
            new="def power(base, exponent):\n    return base ** exponent",
            bad_new="def power(base, exponent):\n    return base * exponent",
        ),
    ]




def hard_tasks() -> list[EvalTask]:
    """Multi-file tasks. They are meant for a real model, not the scripted oracle.

    Each one requires reading more than one file, changing more than one place,
    and re-running the tests. They are the tasks that actually expose missing
    tools (search, better planning) and context limits.
    """
    return [
        EvalTask(
            id="rename_line_total",
            prompt=(
                "line_total() must take a required third argument, discount (0.0 to 1.0), "
                "and apply it to the line. Change the signature in shop/pricing.py and update "
                "every caller in the shop package so the tests pass. Keep the rounding to 2 decimals."
            ),
            files={
                "shop/__init__.py": "",
                "shop/pricing.py": (
                    "def line_total(price, qty):\n"
                    "    return round(price * qty, 2)\n\n\n"
                    "def order_total(lines):\n"
                    "    return round(sum(line_total(price, qty) for price, qty in lines), 2)\n"
                ),
                "shop/cart.py": (
                    "from .pricing import line_total\n\n\n"
                    "def cart_total(items):\n"
                    "    total = 0.0\n"
                    "    for item in items:\n"
                    "        total += line_total(item['price'], item['qty'])\n"
                    "    return round(total, 2)\n"
                ),
                "shop/invoice.py": (
                    "from .pricing import line_total\n\n\n"
                    "def invoice_total(rows):\n"
                    "    return round(sum(line_total(row['unit'], row['count']) for row in rows), 2)\n\n\n"
                    "def invoice_line(row):\n"
                    "    return line_total(row['unit'], row['count'])\n"
                ),
                "shop/report.py": (
                    "from .pricing import line_total\n\n\n"
                    "def report_line(price, qty):\n"
                    "    return f'{line_total(price, qty):.2f}'\n"
                ),
                "shop/api.py": (
                    "from .pricing import line_total\n\n\n"
                    "def quote(price, qty):\n"
                    "    return {'total': line_total(price, qty)}\n"
                ),
                "shop/legacy.py": (
                    "from .pricing import line_total\n\n\n"
                    "def legacy_total(price, qty):\n"
                    "    return line_total(price, qty)\n"
                ),
                "tests/test_shop.py": (
                    "import unittest\n"
                    "from shop.pricing import line_total, order_total\n"
                    "from shop.cart import cart_total\n"
                    "from shop.invoice import invoice_total, invoice_line\n"
                    "from shop.report import report_line\n"
                    "from shop.api import quote\n"
                    "from shop.legacy import legacy_total\n\n\n"
                    "class ShopTest(unittest.TestCase):\n"
                    "    def test_discount(self):\n"
                    "        self.assertEqual(line_total(100, 2, 0.1), 180.0)\n\n"
                    "    def test_no_discount(self):\n"
                    "        self.assertEqual(line_total(10, 3, 0.0), 30.0)\n\n"
                    "    def test_order_total(self):\n"
                    "        self.assertEqual(order_total([(10, 2), (5, 4)]), 40.0)\n\n"
                    "    def test_cart_total(self):\n"
                    "        self.assertEqual(cart_total([{'price': 10, 'qty': 2}]), 20.0)\n\n"
                    "    def test_invoice(self):\n"
                    "        self.assertEqual(invoice_total([{'unit': 10, 'count': 2}]), 20.0)\n"
                    "        self.assertEqual(invoice_line({'unit': 10, 'count': 2}), 20.0)\n\n"
                    "    def test_report_api_legacy(self):\n"
                    "        self.assertEqual(report_line(10, 2), '20.00')\n"
                    "        self.assertEqual(quote(10, 2), {'total': 20.0})\n"
                    "        self.assertEqual(legacy_total(10, 2), 20.0)\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="",
            old="",
            new="",
        ),
        EvalTask(
            id="move_slugify",
            prompt=(
                "Move slugify() from app/utils.py into a new module app/text.py. Update views.py "
                "and api.py to import it from there. The tests import app.text; make the whole "
                "suite pass. Do not change the tests."
            ),
            files={
                "app/__init__.py": "",
                "app/utils.py": (
                    "def slugify(text):\n"
                    "    return text.strip().lower().replace(' ', '-')\n\n\n"
                    "def normalize(text):\n"
                    "    return ' '.join(text.split())\n"
                ),
                "app/views.py": (
                    "from .utils import normalize, slugify\n\n\n"
                    "def make_slug(title):\n"
                    "    return slugify(normalize(title))\n"
                ),
                "app/api.py": (
                    "from .utils import slugify\n\n\n"
                    "def slug_endpoint(payload):\n"
                    "    return {'slug': slugify(payload['title'])}\n"
                ),
                "tests/test_text.py": (
                    "import unittest\n"
                    "from app.text import slugify\n"
                    "from app.views import make_slug\n"
                    "from app.api import slug_endpoint\n\n\n"
                    "class TextTest(unittest.TestCase):\n"
                    "    def test_slugify(self):\n"
                    "        self.assertEqual(slugify('  Hello World  '), 'hello-world')\n\n"
                    "    def test_views(self):\n"
                    "        self.assertEqual(make_slug('  Hello   World '), 'hello-world')\n\n"
                    "    def test_api(self):\n"
                    "        self.assertEqual(slug_endpoint({'title': 'A B'}), {'slug': 'a-b'})\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="",
            old="",
            new="",
        ),
        EvalTask(
            id="two_bugs",
            prompt=(
                "The billing tests fail in two places. Find both bugs, fix them in the source, "
                "and prove the suite passes. Read the docstrings: percent is 0-100, rate is 0-1."
            ),
            files={
                "billing/__init__.py": "",
                "billing/discount.py": (
                    "def apply_discount(amount, percent):\n"
                    "    # percent is an integer from 0 to 100\n"
                    "    return amount - percent\n"
                ),
                "billing/tax.py": (
                    "def add_tax(amount, rate):\n"
                    "    # rate is a fraction from 0 to 1\n"
                    "    return amount + rate\n"
                ),
                "tests/test_billing.py": (
                    "import unittest\n"
                    "from billing.discount import apply_discount\n"
                    "from billing.tax import add_tax\n\n\n"
                    "class BillingTest(unittest.TestCase):\n"
                    "    def test_discount(self):\n"
                    "        self.assertEqual(apply_discount(200, 10), 180.0)\n\n"
                    "    def test_tax(self):\n"
                    "        self.assertEqual(add_tax(100, 0.2), 120.0)\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="",
            old="",
            new="",
        ),
        EvalTask(
            id="rename_wide",
            prompt=(
                "Rename to_cents() to to_minor_units() in pkg/money.py and update every caller "
                "under pkg/services. The tests import the new name; if any module still imports "
                "the old name, the whole suite fails. Search the package before you edit."
            ),
            files={
                "pkg/__init__.py": "",
                "pkg/money.py": (
                    "def to_cents(dollars):\n"
                    "    return int(round(dollars * 100))\n"
                ),
                "pkg/services/__init__.py": "",
                "pkg/services/a.py": "from ..money import to_cents\n\n\ndef amount_a(d):\n    return to_cents(d)\n",
                "pkg/services/b.py": "from ..money import to_cents\n\n\ndef amount_b(d):\n    return to_cents(d)\n",
                "pkg/services/c.py": "from ..money import to_cents\n\n\ndef amount_c(d):\n    return to_cents(d)\n",
                "pkg/services/d.py": "from ..money import to_cents\n\n\ndef amount_d(d):\n    return to_cents(d)\n",
                "pkg/services/e.py": "from ..money import to_cents\n\n\ndef amount_e(d):\n    return to_cents(d)\n",
                "pkg/services/f.py": "from ..money import to_cents\n\n\ndef amount_f(d):\n    return to_cents(d)\n",
                "pkg/services/g.py": "from ..money import to_cents\n\n\ndef amount_g(d):\n    return to_cents(d)\n",
                "pkg/services/h.py": "from ..money import to_cents\n\n\ndef amount_h(d):\n    return to_cents(d)\n",
                "pkg/services/i.py": "from ..money import to_cents\n\n\ndef amount_i(d):\n    return to_cents(d)\n",
                "tests/test_services.py": (
                    "import unittest\n"
                    "from pkg.money import to_minor_units\n"
                    "from pkg.services import a, b, c, d, e, f, g, h, i\n\n\n"
                    "class ServicesTest(unittest.TestCase):\n"
                    "    def test_money(self):\n"
                    "        self.assertEqual(to_minor_units(1.5), 150)\n\n"
                    "    def test_all_callers(self):\n"
                    "        for module in (a, b, c, d, e, f, g, h, i):\n"
                    "            name = 'amount_' + module.__name__[-1]\n"
                    "            self.assertEqual(getattr(module, name)(1.5), 150)\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="",
            old="",
            new="",
        ),


        EvalTask(
            id="compat_get",
            prompt=(
                "Add a retries parameter (default 3) to net.client.get. Existing callers must keep "
                "working: get(url, 2) must still treat the second positional argument as timeout. "
                "Keep net.service.fetch_profile working. Do not change the tests."
            ),
            files={
                "net/__init__.py": "",
                "net/client.py": (
                    "DEFAULT_TIMEOUT = 5\n\n\n"
                    "def get(url, timeout=DEFAULT_TIMEOUT):\n"
                    "    \"\"\"Fetch a URL. timeout stays positional for backward compatibility.\"\"\"\n"
                    "    return {'url': url, 'timeout': timeout}\n"
                ),
                "net/service.py": (
                    "from .client import get\n\n\n"
                    "def fetch_profile(user_id):\n"
                    "    return get(f'/users/{user_id}', 10)\n"
                ),
                "tests/test_client.py": (
                    "import unittest\n"
                    "from net.client import get\n"
                    "from net.service import fetch_profile\n\n\n"
                    "class ClientTest(unittest.TestCase):\n"
                    "    def test_positional_timeout(self):\n"
                    "        self.assertEqual(get('/x', 2)['timeout'], 2)\n\n"
                    "    def test_retries(self):\n"
                    "        result = get('/x', timeout=2, retries=1)\n"
                    "        self.assertEqual(result['timeout'], 2)\n"
                    "        self.assertEqual(result['retries'], 1)\n\n"
                    "    def test_service(self):\n"
                    "        self.assertEqual(fetch_profile(7)['timeout'], 10)\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="",
            old="",
            new="",
            checks=[
                behavior_probe(
                    "from net.client import get\n"
                    "from net.service import fetch_profile\n"
                    "assert get('/x', 2)['timeout'] == 2, 'positional timeout broke'\n"
                    "result = get('/x', timeout=2, retries=1)\n"
                    "assert result['timeout'] == 2 and result['retries'] == 1\n"
                    "assert fetch_profile(7)['timeout'] == 10\n"
                )
            ],
        ),
        EvalTask(
            id="minimal_fix",
            prompt=(
                "restock() has a bug. Fix it with the smallest possible diff: one expression, "
                "no rewrites, no renames, no comment changes. The tests already cover it."
            ),
            files={
                "inventory.py": (
                    "\"\"\"Tiny inventory helpers used by the warehouse service.\n\n"
                    "Keep the public functions small and boring.\n"
                    "\"\"\"\n\n\n"
                    "def add_item(stock, sku):\n"
                    "    \"\"\"Add one unit of sku to the stock dict.\"\"\"\n"
                    "    stock[sku] = stock.get(sku, 0) + 1\n"
                    "    return stock\n\n\n"
                    "def remove_item(stock, sku):\n"
                    "    \"\"\"Remove one unit of sku, never going below zero.\"\"\"\n"
                    "    if stock.get(sku, 0) > 0:\n"
                    "        stock[sku] -= 1\n"
                    "    return stock\n\n\n"
                    "def restock(stock, amount):\n"
                    "    \"\"\"Return the new stock level after adding amount.\"\"\"\n"
                    "    # BUG: this subtracts instead of adds\n"
                    "    return stock - amount\n\n\n"
                    "def low_stock(stock, threshold=2):\n"
                    "    \"\"\"Return the skus at or below threshold.\"\"\"\n"
                    "    return sorted([sku for sku, qty in stock.items() if qty <= threshold])\n"
                ),
                "tests/test_inventory.py": (
                    "import unittest\n"
                    "from inventory import add_item, low_stock, remove_item, restock\n\n\n"
                    "class InventoryTest(unittest.TestCase):\n"
                    "    def test_restock(self):\n"
                    "        self.assertEqual(restock(10, 5), 15)\n\n"
                    "    def test_add_remove(self):\n"
                    "        stock = {}\n"
                    "        add_item(stock, 'a')\n"
                    "        add_item(stock, 'a')\n"
                    "        remove_item(stock, 'a')\n"
                    "        self.assertEqual(stock['a'], 1)\n\n"
                    "    def test_low_stock(self):\n"
                    "        self.assertEqual(low_stock({'a': 1, 'b': 5}), ['a'])\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="",
            old="",
            new="",
            checks=[minimal_diff(6)],
        ),
        EvalTask(
            id="add_regression_test",
            prompt=(
                "mean([]) must return 0.0 instead of raising ZeroDivisionError. Fix it and add a "
                "regression test at tests/test_regression.py that fails on the current buggy code "
                "and passes after your fix. Do not modify the existing test file."
            ),
            files={
                "calc/__init__.py": "",
                "calc/stats.py": (
                    "def mean(values):\n"
                    "    return sum(values) / len(values)\n"
                ),
                "tests/test_stats.py": (
                    "import unittest\n"
                    "from calc.stats import mean\n\n\n"
                    "class StatsTest(unittest.TestCase):\n"
                    "    def test_mean(self):\n"
                    "        self.assertEqual(mean([1, 2, 3]), 2)\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="",
            old="",
            new="",
            allow_test_writes=True,
            checks=[regression_test_required()],
        ),

        EvalTask(
            id="large_file_bug",
            prompt=(
                "compute_total() in big.py must apply each item's discount (0.0-1.0) to its line "
                "before summing. It currently ignores the discount. Fix it. The file is large; "
                "read only the part you need."
            ),
            files={
                "big.py": "\n\n".join(
                    f"def helper_{i}(value):\n"
                    f"    \"\"\"Helper {i}. Unrelated to the task.\"\"\"\n"
                    f"    return value + {i}"
                    for i in range(700)
                )
                + "\n\n\n"
                + "def compute_total(items):\n"
                + "    total = 0.0\n"
                + "    for item in items:\n"
                + "        total += item['price'] * item['qty']\n"
                + "    return round(total, 2)\n",
                "tests/test_big.py": (
                    "import unittest\n"
                    "from big import compute_total\n\n\n"
                    "class BigTest(unittest.TestCase):\n"
                    "    def test_no_discount(self):\n"
                    "        self.assertEqual(compute_total([{'price': 10, 'qty': 2, 'discount': 0.0}]), 20.0)\n\n"
                    "    def test_discount(self):\n"
                    "        self.assertEqual(compute_total([{'price': 10, 'qty': 2, 'discount': 0.1}]), 18.0)\n\n"
                    "if __name__ == '__main__':\n"
                    "    unittest.main()\n"
                ),
            },
            target="",
            old="",
            new="",
        ),
    ]


def grade(workspace: Path, command: str = TEST_COMMAND) -> tuple[bool, str]:
    parts = command.split()
    if parts[:1] == ["python"]:
        parts[0] = sys.executable
    env = dict(os.environ)
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
    proc = subprocess.run(
        parts,
        cwd=str(workspace),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        env=env,
    )
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return proc.returncode == 0, output[-1200:]


ModelFactory = Callable[[EvalTask], LLMClient]


def oracle_factory(task: EvalTask) -> LLMClient:
    return ScriptedModel(
        oracle_plan(task.target, task.old, task.new, task.test_command),
        name="oracle",
    )


def lazy_factory(task: EvalTask) -> LLMClient:
    return ScriptedModel(lazy_plan(), name="lazy")


def blind_factory(task: EvalTask) -> LLMClient:
    return ScriptedModel(blind_patch_plan(task.target, task.old, task.bad_new), name="blind")


def default_models() -> dict[str, ModelFactory]:
    return {
        "oracle": oracle_factory,
        "lazy": lazy_factory,
        "blind": blind_factory,
    }


def run_eval(
    root: Path,
    k: int = 2,
    models: dict[str, ModelFactory] | None = None,
    tasks: list[EvalTask] | None = None,
    max_steps: int = 10,
    prices: tuple[float, float] = (0.0, 0.0),
    cache_hit_price: float = 0.0,
) -> dict[str, Any]:
    models = models or default_models()
    tasks = tasks or default_tasks()
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)

    store = RunStore(root / "runs.db")
    tracer = Tracer(root / "trace.jsonl")
    records: list[EvalRecord] = []

    for model_name, factory in models.items():
        for task in tasks:
            for index in range(k):
                workspace = root / "workspaces" / model_name / task.id / f"run{index}"
                if workspace.exists():
                    shutil.rmtree(workspace)
                workspace.mkdir(parents=True)
                task.materialize(workspace)

                policy = Policy(
                    PolicyConfig(
                        workspace=workspace,
                        mode="auto",
                        # The agent may read the tests but must not edit them,
                        # unless the task explicitly asks for a new test.
                        deny_write_patterns=() if task.allow_test_writes else ("tests/*",),
                    )
                )
                loop = AgentLoop(
                    llm=factory(task),
                    tools=ToolRegistry(build_default_tools()),
                    policy=policy,
                    store=store,
                    tracer=tracer,
                    config=LoopConfig(
                        max_steps=max_steps,
                        budget_tokens=16_000,
                        price_per_million_in=prices[0],
                        price_per_million_out=prices[1],
                        price_per_million_cache_hit=cache_hit_price,
                    ),
                    builder=ContextBuilder(SYSTEM_PROMPT, budget_tokens=16_000, keep_last_turns=8),
                )
                started = time.time()
                state = loop.run(task=task.prompt, workspace=workspace)
                tests_ok, test_detail = grade(workspace, task.test_command)

                check_results = []
                for check in [existing_tests_unchanged(), *task.checks]:
                    ok, message = check.fn(workspace, task.files)
                    check_results.append({"name": check.name, "ok": ok, "detail": message})
                checks_ok = all(item["ok"] for item in check_results)
                passed = tests_ok and checks_ok
                if not tests_ok:
                    detail = test_detail
                elif not checks_ok:
                    detail = "; ".join(
                        f"{item['name']}: {item['detail']}" for item in check_results if not item["ok"]
                    )
                else:
                    detail = "tests and checks passed"
                summary = tracer.summary(state.run_id)
                records.append(
                    EvalRecord(
                        task=task.id,
                        model=model_name,
                        run_index=index,
                        run_id=state.run_id,
                        passed=passed,
                        steps=state.step,
                        tokens_in=summary["tokens_in"],
                        tokens_out=summary["tokens_out"],
                        cost_usd=summary["cost_usd"],
                        duration_ms=int((time.time() - started) * 1000),
                        detail=detail,
                        checks=check_results,
                    )
                )

    report = _summarize(records, tasks, list(models), k)
    (root / "report.json").write_text(
        json.dumps({"summary": report, "records": [r.to_dict() for r in records]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    store.close()
    return report


@dataclass
class GateResult:
    passed: bool
    model: str
    accuracy: float
    cost_usd: float
    reasons: list[str] = field(default_factory=list)


def check_gate(
    report: dict[str, Any],
    model: str,
    min_accuracy: float = 0.0,
    max_cost_usd: float = 0.0,
) -> GateResult:
    data = (report.get("models") or {}).get(model)
    if data is None:
        return GateResult(False, model, 0.0, 0.0, [f"model {model!r} is not in the report"])
    accuracy = float(data.get("pass@1", 0.0))
    cost = float(data.get("total_cost_usd", 0.0))
    reasons: list[str] = []
    if accuracy < min_accuracy:
        reasons.append(f"accuracy {accuracy:.2f} < required {min_accuracy:.2f}")
    if max_cost_usd > 0 and cost > max_cost_usd:
        reasons.append(f"cost USD {cost:.4f} > allowed USD {max_cost_usd:.4f}")
    return GateResult(not reasons, model, accuracy, cost, reasons)


def format_summary(report: dict[str, Any], gate: GateResult | None = None) -> str:
    lines = [
        "## Agent harness eval",
        "",
        "| model | pass@1 | pass@k | runs | avg steps | avg tokens | cost USD |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, data in (report.get("models") or {}).items():
        lines.append(
            f"| {name} | {data.get('pass@1', 0):.2f} | {data.get('pass@k', 0):.2f} | "
            f"{data.get('runs', 0)} | {data.get('avg_steps', 0)} | "
            f"{data.get('avg_tokens', 0)} | {data.get('total_cost_usd', 0):.4f} |"
        )
    if gate is not None:
        lines += [
            "",
            f"**Gate {gate.model}: {'PASS' if gate.passed else 'FAIL'}** "
            f"(accuracy {gate.accuracy:.2f}, cost USD {gate.cost_usd:.4f})",
        ]
        for reason in gate.reasons:
            lines.append(f"- {reason}")
    return "\n".join(lines) + "\n"


def write_github_summary(text: str) -> Path | None:
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if not target:
        return None
    path = Path(target)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)
    return path


def _summarize(
    records: list[EvalRecord],
    tasks: list[EvalTask],
    models: list[str],
    k: int,
) -> dict[str, Any]:
    by_model: dict[str, Any] = {}
    for model in models:
        model_records = [r for r in records if r.model == model]
        pass_at_1 = (
            sum(r.passed for r in model_records) / len(model_records) if model_records else 0.0
        )
        per_task = []
        for task in tasks:
            task_runs = [r for r in model_records if r.task == task.id]
            per_task.append(
                {
                    "task": task.id,
                    "passed": sum(r.passed for r in task_runs),
                    "runs": len(task_runs),
                    "pass@k": any(r.passed for r in task_runs),
                }
            )
        by_model[model] = {
            "pass@1": round(pass_at_1, 4),
            "pass@k": round(
                sum(1 for t in per_task if t["pass@k"]) / len(per_task) if per_task else 0.0, 4
            ),
            "runs": len(model_records),
            "tasks": per_task,
            "avg_steps": round(
                sum(r.steps for r in model_records) / len(model_records), 2
            ) if model_records else 0.0,
            "avg_tokens": round(
                sum(r.tokens_in + r.tokens_out for r in model_records) / len(model_records), 1
            ) if model_records else 0.0,
            "total_cost_usd": round(sum(r.cost_usd for r in model_records), 6),
            "failures": [
                {
                    "task": r.task,
                    "run": r.run_index,
                    "detail": r.detail,
                    "failed_checks": [c for c in r.checks if not c["ok"]],
                }
                for r in model_records
                if not r.passed
            ],
        }
    return {"k": k, "models": by_model, "tasks": [t.id for t in tasks]}
