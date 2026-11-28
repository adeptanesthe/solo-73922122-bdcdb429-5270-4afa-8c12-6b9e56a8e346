"""引擎纯函数单测。直接 python -I -m unittest 亦可运行（自带 sys.path 引导）。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import unittest  # noqa: E402

from app.engine import Level, Leg, evaluate_combo, find_best_locked_combo  # noqa: E402


def make_levels(rows):
    return [
        Level(level_id=i, strike=s, bid=b, ask=a, bid_size=bs, ask_size=as_)
        for i, (s, b, a, bs, as_) in enumerate(rows)
    ]


class EngineTests(unittest.TestCase):
    def test_min_profit_bull_spread_at_zero_and_between_strikes(self):
        # 买 K=10000 @500，卖 K=11000 @120：净权利金 -380；
        # S<=10000 时净收益恒为 -380，S=11000 时为 620。
        legs = (
            Leg(0, 10000, "buy", 1, 500),
            Leg(1, 11000, "sell", 1, 120),
        )
        result = evaluate_combo(legs)
        self.assertEqual(result.premium, -380)
        self.assertEqual(result.min_profit, -380)
        self.assertIn(0, result.worst_points)
        self.assertIn(10000, result.worst_points)
        at_11000 = next(p for p in result.payoff_curve if p["s"] == 11000)
        self.assertEqual(at_11000["profit"], 620)

    def test_locked_combo_single_lot_found(self):
        # 卖 K=10000 @480（吃买一）+ 买 K=10100 @360（吃卖一）：
        # 单手净权利金 +120，行权端最大支出 = 行权价差 100 => 单手保证 20 分。
        # 两档余量均为 1 手，组合只能单手。
        levels = make_levels([
            (10000, 480, 500, 1, 1),
            (10100, 350, 360, 1, 1),
        ])
        best = find_best_locked_combo(levels)
        self.assertIsNotNone(best)
        self.assertEqual(best.min_profit, 20)
        self.assertEqual(best.total_lots, 2)  # 两条腿各 1 手
        self.assertEqual(
            {leg.level_id: leg.side for leg in best.legs}, {0: "sell", 1: "buy"}
        )

    def test_two_lots_per_leg_doubles_guaranteed_profit(self):
        levels = make_levels([
            (10000, 480, 500, 2, 2),
            (10100, 350, 360, 2, 2),
        ])
        best = find_best_locked_combo(levels)
        # 两腿各 2 手（共 4 手）：净权利金 240 - 最大行权支出 200 = 保证 40 分
        self.assertEqual(best.min_profit, 40)
        self.assertEqual(best.total_lots, 4)
        self.assertEqual(best.total_legs, 2)

    def test_size_constraint_blocks_larger_combo(self):
        levels = make_levels([
            (10000, 480, 500, 1, 2),  # 买一仅 1 手 => 卖出腿最多 1 手
            (10100, 350, 360, 2, 2),
        ])
        best = find_best_locked_combo(levels)
        # 受余量约束只能"卖 1 手 + 买 1 手"（多买会压低保证收益），保证 20 分
        self.assertEqual(best.min_profit, 20)
        self.assertEqual(best.total_lots, 2)
        sell_leg = next(leg for leg in best.legs if leg.side == "sell")
        self.assertEqual(sell_leg.qty, 1)

    def test_no_arbitrage_book_returns_none(self):
        levels = make_levels([
            (9000, 850, 870, 5, 5),
            (10000, 480, 500, 5, 5),
            (11000, 100, 120, 5, 5),
        ])
        self.assertIsNone(find_best_locked_combo(levels))

    def test_zero_slope_interval_min_at_zero(self):
        # 买 K=100 @0 + 卖 K=200 @50：净权利金 +50，总持仓量为 0，
        # S>=200 后净收益恒为 50 + (S-100) - (S-200) = 150；最低在 S∈[0,100] = 50。
        levels = make_levels([
            (100, 0, 0, 5, 5),
            (200, 50, 60, 1, 5),  # 买一仅 1 手 => 最优为单手，保证 50 分
        ])
        best = find_best_locked_combo(levels)
        self.assertIsNotNone(best)
        self.assertEqual(best.min_profit, 50)
        self.assertIn(0, best.worst_points)

    def test_naked_short_call_never_locked_profit(self):
        # 裸卖看涨：权利金为正但末端收益 -∞，min_profit 为 None，不得被选为锁利组合。
        levels = make_levels([
            (10000, 480, 500, 5, 5),
            (11000, 100, 120, 5, 5),
        ])
        self.assertIsNone(find_best_locked_combo(levels))

        naked = evaluate_combo((Leg(0, 10000, "sell", 2, 480),))
        self.assertIsNone(naked.min_profit)
        self.assertEqual(naked.worst_points, (None,))
        self.assertEqual(naked.premium, 960)  # 断点上仍可看到权利金收入

    def test_sample_book_has_expected_locked_combo(self):
        from app.store import sample_levels

        best = find_best_locked_combo(sample_levels())
        self.assertIsNotNone(best)
        # 卖 K=10000 两手 + 买 K=10100 两手：净权利金 240 - 最大行权支出 200 = 40 分
        self.assertEqual(best.min_profit, 40)
        self.assertEqual(best.total_lots, 4)
        self.assertEqual(
            sorted(leg.level_id for leg in best.legs), [1, 2]  # K=10000 与 K=10100
        )
        self.assertEqual(
            {leg.level_id: leg.side for leg in best.legs}, {1: "sell", 2: "buy"}
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
