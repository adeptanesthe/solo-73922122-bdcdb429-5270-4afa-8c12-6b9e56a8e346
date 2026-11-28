"""盘口内存存储、试算令牌与成交扣减（线程安全，单进程内有效）。"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field

from .engine import Level, find_best_locked_combo

# 试算生命周期：
#   open        试算刚生成，可确认
#   filled      已成功成交（同一试算只成交一次，再次确认拒绝）
#   invalidated 试算后盘口被更新/重置，快照已过期
VALIDATION_ERROR = "validation"
STALE_ERROR = "stale"
CHANGED_ERROR = "changed"
INSUFFICIENT_ERROR = "insufficient"
USED_ERROR = "used"


class StoreError(ValueError):
    """带机器可读 code 的业务异常。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Trial:
    trial_id: str
    snapshot: tuple[Level, ...]
    min_profit: int
    result: dict
    status: str = "open"  # open | filled | invalidated
    fills: list[dict] = field(default_factory=list)


def _as_int(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise StoreError(VALIDATION_ERROR, f"{name} 必须为整数")
    return value


def validate_levels(payload) -> list[Level]:
    """校验并归一化盘口档位（1..8 档，行权价唯一，非负整数，bid<=ask）。"""
    if not isinstance(payload, list):
        raise StoreError(VALIDATION_ERROR, "levels 必须为数组")
    if not 1 <= len(payload) <= 8:
        raise StoreError(VALIDATION_ERROR, "盘口档位数须在 1..8 之间")

    levels: list[Level] = []
    seen_strikes: set[int] = set()
    for idx, raw in enumerate(payload):
        if not isinstance(raw, dict):
            raise StoreError(VALIDATION_ERROR, f"第 {idx + 1} 档必须为对象")
        missing = [k for k in ("strike", "bid", "ask", "bid_size", "ask_size") if k not in raw]
        if missing:
            raise StoreError(VALIDATION_ERROR, f"第 {idx + 1} 档缺少字段: {', '.join(missing)}")
        strike = _as_int(raw["strike"], "strike")
        bid = _as_int(raw["bid"], "bid")
        ask = _as_int(raw["ask"], "ask")
        bid_size = _as_int(raw["bid_size"], "bid_size")
        ask_size = _as_int(raw["ask_size"], "ask_size")
        if strike <= 0:
            raise StoreError(VALIDATION_ERROR, f"第 {idx + 1} 档行权价须为正整数")
        if strike in seen_strikes:
            raise StoreError(VALIDATION_ERROR, f"行权价 {strike} 重复")
        if bid < 0 or ask < 0 or bid_size < 0 or ask_size < 0:
            raise StoreError(VALIDATION_ERROR, f"第 {idx + 1} 档价格与余量须为非负整数")
        if bid > ask:
            raise StoreError(VALIDATION_ERROR, f"第 {idx + 1} 档买一价不得高于卖一价")
        seen_strikes.add(strike)
        levels.append(
            Level(
                level_id=idx,
                strike=strike,
                bid=bid,
                ask=ask,
                bid_size=bid_size,
                ask_size=ask_size,
            )
        )
    return levels


class BookStore:
    def __init__(self, initial_levels: list[Level]):
        self._lock = threading.RLock()
        self._levels: list[Level] = list(initial_levels)
        self._trials: dict[str, Trial] = {}
        self._trades: list[dict] = []
        self._trade_seq = 0

    # ---------- 盘口 ----------
    def get_book(self) -> dict:
        with self._lock:
            return {
                "levels": [lv.to_dict() for lv in self._levels],
                "open_trials": [
                    t.trial_id for t in self._trials.values() if t.status == "open"
                ],
                "trades": list(self._trades),
            }

    def replace_book(self, payload) -> dict:
        levels = validate_levels(payload)
        with self._lock:
            self._levels = levels
            self._invalidate_open_trials()
            return self.get_book()

    def update_level(self, level_id: int, payload) -> dict:
        """单档报价/余量更新；level_id 为当前盘口下标（0 起）。"""
        with self._lock:
            if not isinstance(level_id, int) or not 0 <= level_id < len(self._levels):
                raise StoreError(VALIDATION_ERROR, "level_id 超出当前盘口范围")
            if not isinstance(payload, dict):
                raise StoreError(VALIDATION_ERROR, "更新内容必须为对象")
            current = self._levels[level_id]
            merged = {
                "strike": current.strike,
                "bid": current.bid,
                "ask": current.ask,
                "bid_size": current.bid_size,
                "ask_size": current.ask_size,
            }
            for key in merged:
                if key in payload:
                    merged[key] = payload[key]
            # 复用整体校验，保证更新后仍满足全部约束（行权价唯一性等）
            rebuilt_payload = [lv.to_dict() for lv in self._levels]
            rebuilt_payload[level_id] = merged
            new_levels = validate_levels(rebuilt_payload)
            self._levels = new_levels
            self._invalidate_open_trials()
            return self.get_book()

    # ---------- 试算 ----------
    def create_trial(self) -> dict:
        with self._lock:
            best = find_best_locked_combo(list(self._levels))
            snapshot = tuple(Level(**lv.to_dict()) for lv in self._levels)
            trial_id = uuid.uuid4().hex
            if best is None:
                trial = Trial(
                    trial_id=trial_id,
                    snapshot=snapshot,
                    min_profit=0,
                    result={"found": False},
                )
            else:
                trial = Trial(
                    trial_id=trial_id,
                    snapshot=snapshot,
                    min_profit=best.min_profit,
                    result={"found": True, "combo": best.to_dict()},
                )
            self._trials[trial_id] = trial
            return {
                "trial_id": trial_id,
                "found": best is not None,
                "combo": best.to_dict() if best is not None else None,
                "snapshot": [lv.to_dict() for lv in snapshot],
            }

    # ---------- 成交 ----------
    def execute_trial(self, trial_id: str) -> dict:
        with self._lock:
            trial = self._trials.get(trial_id)
            if trial is None:
                raise StoreError(VALIDATION_ERROR, "试算不存在")
            if trial.status == "filled":
                raise StoreError(USED_ERROR, "该试算已成交，同一试算只允许成交一次")
            if trial.status == "invalidated":
                raise StoreError(
                    STALE_ERROR, "盘口已在试算后更新，快照过期，请用最新盘口重新试算"
                )
            if not trial.result.get("found"):
                raise StoreError(VALIDATION_ERROR, "该试算未找到可锁利组合，无法成交")

            legs = trial.result["combo"]["legs"]
            current = {lv.level_id: lv for lv in self._levels}
            snap = {lv.level_id: lv for lv in trial.snapshot}

            # 正常 HTTP 流程中，任何盘口更新都会先把 trial 置为 invalidated 并被上面拦截；
            # 下面两道"当前值 vs 试算值"的逐项核对是第二道防线：保证即便状态标记被绕过，
            # 各腿对手价与余量仍与试算完全一致才允许扣减。任一项不符即整单拒绝、盘口不变。

            # 1) 各腿对手价与试算快照一致
            for leg in legs:
                lid = leg["level_id"]
                if lid not in current:
                    raise StoreError(
                        CHANGED_ERROR, f"档位 {lid} 已不存在，拒绝成交，盘口保持不变"
                    )
                price_field = "ask" if leg["side"] == "buy" else "bid"
                current_price = getattr(current[lid], price_field)
                if current_price != leg["price"]:
                    raise StoreError(
                        CHANGED_ERROR,
                        f"档位 {lid} 对手价已变化（试算 {leg['price']} 分 -> "
                        f"当前 {current_price} 分），拒绝成交，盘口保持不变",
                    )
                if getattr(snap[lid], price_field) != leg["price"]:
                    # 理论上不会发生：快照与试算结果同源
                    raise StoreError(
                        CHANGED_ERROR, f"档位 {lid} 试算快照内部不一致，拒绝成交"
                    )

            # 2) 余量足够
            for leg in legs:
                lv = current[leg["level_id"]]
                available = lv.ask_size if leg["side"] == "buy" else lv.bid_size
                if available < leg["qty"]:
                    raise StoreError(
                        INSUFFICIENT_ERROR,
                        f"档位 {leg['level_id']} 余量不足（需要 {leg['qty']} 手，"
                        f"仅剩 {available} 手），拒绝成交，盘口保持不变",
                    )

            # 3) 一并扣减（原子提交）
            remaining = {lv.level_id: lv for lv in self._levels}
            fill_rows = []
            for leg in legs:
                lv = remaining[leg["level_id"]]
                if leg["side"] == "buy":
                    updated = Level(
                        lv.level_id, lv.strike, lv.bid, lv.ask,
                        lv.bid_size, lv.ask_size - leg["qty"],
                    )
                else:
                    updated = Level(
                        lv.level_id, lv.strike, lv.bid, lv.ask,
                        lv.bid_size - leg["qty"], lv.ask_size,
                    )
                remaining[leg["level_id"]] = updated
                fill_rows.append(dict(leg))
            self._levels = [remaining[lv.level_id] for lv in self._levels]

            self._trade_seq += 1
            trade = {
                "trade_id": self._trade_seq,
                "trial_id": trial_id,
                "legs": [dict(leg) for leg in legs],
                "guaranteed_min_profit": trial.min_profit,
            }
            self._trades.append(trade)
            trial.status = "filled"
            trial.fills = fill_rows
            return {
                "status": "filled",
                "trade": trade,
                "book": self.get_book(),
            }

    def list_trades(self) -> list[dict]:
        with self._lock:
            return list(self._trades)

    # ---------- 内部 ----------
    def _invalidate_open_trials(self) -> None:
        for trial in self._trials.values():
            if trial.status == "open":
                trial.status = "invalidated"


def sample_levels() -> list[Level]:
    """内置报价样例（6 档）。

    其中 K=10000 与 K=10100 两档存在错误定价，可构造锁利的熊市看涨价差：
      卖出 K=10000（吃买一 480）+ 买入 K=10100（吃卖一 360），
      单手开仓净权利金 = 480-360 = 120 分，
      行权端单手最大支出 = 10100-10000 = 100 分（S>=10100 时），
      单手任意 S>=0 的最低净收益 = 120-100 = 20 分 > 0。
    两档余量均为 2 手，最优组合为两腿各 2 手（共 4 手）：
    净权利金 2*120=240 分，最大行权支出 2*100=200 分，保证净收益 40 分。
    其余档位报价正常，单独或组合均无法保证正收益（裸卖看涨因末端收益 -∞ 被排除）。
    """
    rows = [
        # strike,  bid,  ask, bid_size, ask_size
        (9000,   850,  870,        5,        5),
        (10000,  480,  500,        2,        2),
        (10100,  350,  360,        2,        2),
        (12000,   30,   45,        6,        6),
        (13000,    8,   15,        8,        8),
        (14000,    2,    6,       10,       10),
    ]
    return [
        Level(level_id=i, strike=s, bid=b, ask=a, bid_size=bs, ask_size=as_)
        for i, (s, b, a, bs, as_) in enumerate(rows)
    ]
