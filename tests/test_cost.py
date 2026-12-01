import unittest

from harness.loop import LoopConfig, estimate_cost
from harness.types import Usage

CONFIG = LoopConfig(
    price_per_million_in=1.0,
    price_per_million_out=2.0,
    price_per_million_cache_hit=0.1,
)


class CostTest(unittest.TestCase):
    def test_no_cache(self):
        usage = Usage(tokens_in=1_000_000, tokens_out=0)
        self.assertAlmostEqual(estimate_cost(usage, CONFIG), 1.0)

    def test_all_cache_hit(self):
        usage = Usage(tokens_in=1_000_000, tokens_out=0, cache_hit_tokens=1_000_000)
        self.assertAlmostEqual(estimate_cost(usage, CONFIG), 0.1)

    def test_mixed(self):
        usage = Usage(
            tokens_in=1_000_000,
            tokens_out=1_000_000,
            cache_hit_tokens=500_000,
            cache_miss_tokens=500_000,
        )
        self.assertAlmostEqual(estimate_cost(usage, CONFIG), 0.05 + 0.5 + 2.0)

    def test_hit_without_miss_field(self):
        usage = Usage(tokens_in=1_000_000, cache_hit_tokens=200_000)
        self.assertAlmostEqual(estimate_cost(usage, CONFIG), 0.02 + 0.8)
