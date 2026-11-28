"""期权组合锁利试算引擎（纯函数，无 Flask 依赖，便于单测）。

约定（全部金额单位为整数"分"，每手对应一份标的）：
- 合成欧式看涨期权，行权价 K、到期标的价 S 均以分计；S >= 0。
- 买入 1 手：按卖一价 ask 成交，开仓现金流为 -ask，到期行权损益为 max(S-K, 0)。
- 卖出 1 手：按买一价 bid 成交，开仓现金流为 +bid，到期行权损益为 -max(S-K, 0)。
- 一条腿的方向带符号数量 q：买入 q=+n，卖出 q=-n（n 为 1..2 的手数）。
- 组合到期净收益 = 净权利金现金流 + Σ q_i * max(S-K_i, 0)，是 S 的分段线性凸函数。
  当总持仓量 Q=Σq_i >= 0 时，末端斜率非负，最小值只可能出现在 S=0 或某个行权价处
  （斜率为 0 的水平段同样被端点覆盖）；Q < 0 时末端向下、S→∞ 净收益→-∞，
  不可能保证正收益（裸卖看涨即属此类）。
- 约束：最多选 4 档；每档要么不选，要么只买或只卖 1~2 手且不超过对手方余量；
  总手数不超过 8（=4 档 × 2 手）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations, product
from typing import Optional

MAX_LEVELS = 8
MAX_LEGS = 4
MAX_LOTS_PER_LEG = 2
# 每档被选中时的可枚举动作：正号为买入手数，负号为卖出手数
CHOSEN_ACTIONS = (1, 2, -1, -2)


@dataclass(frozen=True)
class Level:
    """盘口一档。"""

    level_id: int
    strike: int          # 行权价（分）
    bid: int             # 买一价（分）：本方卖出时的对手价
    ask: int             # 卖一价（分）：本方买入时的对手价
    bid_size: int        # 买一可成交手数（可供本方卖出）
    ask_size: int        # 卖一可成交手数（可供本方买入）

    def to_dict(self) -> dict:
        return {
            "level_id": self.level_id,
            "strike": self.strike,
            "bid": self.bid,
            "ask": self.ask,
            "bid_size": self.bid_size,
            "ask_size": self.ask_size,
        }


@dataclass(frozen=True)
class Leg:
    level_id: int
    strike: int
    side: str            # "buy" | "sell"
    qty: int             # 手数 1..2
    price: int           # 实际对手价（买入=ask，卖出=bid），分

    def signed_qty(self) -> int:
        return self.qty if self.side == "buy" else -self.qty

    def to_dict(self) -> dict:
        return {
            "level_id": self.level_id,
            "strike": self.strike,
            "side": self.side,
            "qty": self.qty,
            "price": self.price,
        }


@dataclass(frozen=True)
class ComboResult:
    legs: tuple[Leg, ...]
    premium: int         # 开仓净权利金现金流（分，正=净收入）
    # 全 S>=0 上的最低净收益（分）；末端向下时下确界为 -∞，取 None
    min_profit: Optional[int]
    worst_points: tuple  # 取得最低净收益的 S 点（分）；None 元素表示 S→+∞
    payoff_curve: tuple[dict, ...]  # 各断点上的净收益，供页面展示
    total_legs: int = field(init=False)
    total_lots: int = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "total_legs", len(self.legs))
        object.__setattr__(self, "total_lots", sum(leg.qty for leg in self.legs))

    def to_dict(self) -> dict:
        return {
            "legs": [leg.to_dict() for leg in self.legs],
            "premium": self.premium,
            "min_profit": self.min_profit,
            "worst_points": [
                ("+infinity" if point is None else point) for point in self.worst_points
            ],
            "payoff_curve": list(self.payoff_curve),
            "total_legs": self.total_legs,
            "total_lots": self.total_lots,
        }


def _build_leg(level: Level, action: int) -> Leg:
    if action > 0:  # 买入：吃卖一
        return Leg(level.level_id, level.strike, "buy", action, level.ask)
    # 卖出：吃买一
    return Leg(level.level_id, level.strike, "sell", -action, level.bid)


def _action_feasible(level: Level, action: int) -> bool:
    if action == 0:
        return True
    if action > 0:
        return action <= level.ask_size
    return -action <= level.bid_size


def evaluate_combo(legs: tuple[Leg, ...]) -> ComboResult:
    """计算给定腿组合的净权利金、最低净收益与盈亏断点。

    净收益 f(S) 是 S>=0 上的分段线性凸函数，断点为 0 与各行权价。
    设总持仓量 Q=Σq_i（买入为正、卖出为负），末端斜率即 Q：
      - Q > 0：末端向上，最小值在最小 S 一侧，只需比较断点；
      - Q = 0：末端走平（水平段的取值仍被某断点覆盖），只需比较断点；
      - Q < 0：末端向下，S→∞ 时 f(S)→-∞，下确界为负无穷，
        不存在有限的最低净收益，记 min_profit 为负无穷标记，这类组合
        （含裸卖看涨）不可能"保证正收益"。
    """
    premium = 0
    signed = []  # (strike, signed_qty)
    total_q = 0
    for leg in legs:
        q = leg.signed_qty()
        total_q += q
        signed.append((leg.strike, q))
        premium += -q * leg.price  # 买入 q>0 时 -q*ask 为支出，卖出为收入

    # 分段线性函数，断点取 0 与全部行权价
    breaks = sorted({0} | {strike for strike, _ in signed})

    def profit_at(s: int) -> int:
        exercise = sum(q * (s - strike) for strike, q in signed if s > strike)
        return premium + exercise

    curve = tuple({"s": s, "profit": profit_at(s)} for s in breaks)

    if total_q < 0:
        # 末端向下：下确界 -∞（不可达），用 None 表达负无穷
        min_profit = None
        worst = (None,)  # None 表示 S→+∞
    else:
        finite_min = min(point["profit"] for point in curve)
        min_profit = finite_min
        worst = tuple(point["s"] for point in curve if point["profit"] == finite_min)
    return ComboResult(tuple(legs), premium, min_profit, worst, curve)


def _combo_sort_key(result: ComboResult) -> tuple:
    """确定性的并列排序：腿少、手数少、按 level_id/方向/手数的字典序。"""
    leg_key = tuple(
        (leg.level_id, 0 if leg.side == "buy" else 1, leg.qty) for leg in result.legs
    )
    return (result.total_legs, result.total_lots, leg_key)


def _iter_feasible_combos(levels: list[Level]):
    """生成全部满足约束的可行腿组合。

    先选 k=1..4 个档位（C(n,k)），再对选中档位枚举 4 个单向动作；
    8 档时组合数上限约 2.2 万，远小于 5^8 笛卡尔积。
    每档手数 1..2，故总手数天然 <= 2*腿数 <= 8，无需再单独剪枝。
    """
    n = len(levels)
    for k in range(1, min(MAX_LEGS, n) + 1):
        for idxs in combinations(range(n), k):
            chosen = [levels[i] for i in idxs]
            for actions in product(CHOSEN_ACTIONS, repeat=k):
                legs = []
                for level, action in zip(chosen, actions):
                    if not _action_feasible(level, action):
                        break
                    legs.append(_build_leg(level, action))
                else:
                    yield tuple(legs)


def find_best_locked_combo(levels: list[Level]) -> Optional[ComboResult]:
    """枚举全部可行组合，返回"最低净收益最高且为正"的组合；没有则返回 None。"""
    if not 1 <= len(levels) <= MAX_LEVELS:
        raise ValueError(f"盘口档位数须在 1..{MAX_LEVELS} 之间")

    best: Optional[ComboResult] = None
    for legs in _iter_feasible_combos(levels):
        result = evaluate_combo(legs)
        if result.min_profit is None or result.min_profit <= 0:
            continue  # 只要保证为正的组合（排除末端向下的裸卖类组合）
        if best is None or result.min_profit > best.min_profit or (
            result.min_profit == best.min_profit and _combo_sort_key(result) < _combo_sort_key(best)
        ):
            best = result
    return best


def count_feasible_combos(levels: list[Level]) -> int:
    """统计满足腿数/手数/余量约束的可行组合数（含不盈利的），供页面展示枚举规模。"""
    return sum(1 for _ in _iter_feasible_combos(levels))
