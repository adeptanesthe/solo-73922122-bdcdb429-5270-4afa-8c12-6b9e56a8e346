#!/usr/bin/env python3
"""端到端演示脚本（仅用标准库，可 `python3 -I scripts/demo.py` 运行）。

流程：
  1. 读取内置样例盘口
  2. 试算 -> 找到保证正收益组合，打印各腿与保证净收益
  3. 确认成交 -> 核对对手价与余量后一并扣减，打印扣减后的盘口
  4. 用剩余盘口再次试算 -> 应提示找不到可锁利组合
  5. 同一试算再次成交 -> 被拒（一次性令牌），盘口不变
  6. 重置 -> 新试算 -> 改单档报价后确认 -> 被拒（快照失效），盘口保持改动后的状态

用法：python3 scripts/demo.py [--base-url http://127.0.0.1:8000]
"""

import argparse
import json
import sys
import urllib.error
import urllib.request


def call(method: str, url: str, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode())


def section(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    section("1. 读取盘口（内置样例，6 档）")
    status, book = call("GET", f"{base}/api/book")
    assert status == 200, book
    for lv in book["levels"]:
        print(f"  档位#{lv['level_id']} K={lv['strike']:>5}  "
              f"买一 {lv['bid']:>3} x{lv['bid_size']:>2} 手 | "
              f"卖一 {lv['ask']:>3} x{lv['ask_size']:>2} 手")

    section("2. 试算最优锁利组合")
    status, trial = call("POST", f"{base}/api/trials")
    assert status == 200, trial
    trial_id = trial["trial_id"]
    if not trial["found"]:
        print("  未找到可锁利组合（样例盘口应能找到，请检查服务端状态）")
        return 1
    combo = trial["combo"]
    print(f"  试算编号: {trial_id}")
    for leg in combo["legs"]:
        side = "买入" if leg["side"] == "buy" else "卖出"
        print(f"  腿: 档位#{leg['level_id']} K={leg['strike']} {side} "
              f"{leg['qty']} 手 @ 对手价 {leg['price']} 分")
    print(f"  开仓净权利金: {combo['premium']} 分")
    print(f"  保证净收益（任意 S>=0 的最低值）: {combo['min_profit']} 分")
    print(f"  最差情形 S: {combo['worst_points']}")

    section("3. 确认成交（服务端再次核对对手价与余量，全部满足才一并扣减）")
    status, result = call("POST", f"{base}/api/trials/{trial_id}/execute")
    assert status == 200, result
    print(f"  成交号 #{result['trade']['trade_id']}，保证净收益 "
          f"{result['trade']['guaranteed_min_profit']} 分")
    print("  扣减后相关档位余量：")
    for lv in result["book"]["levels"]:
        if lv["level_id"] in (leg["level_id"] for leg in combo["legs"]):
            print(f"  档位#{lv['level_id']} K={lv['strike']}  "
                  f"买一余量 {lv['bid_size']} 手 | 卖一余量 {lv['ask_size']} 手")

    section("4. 用剩余盘口再次试算（应找不到可锁利组合）")
    status, trial2 = call("POST", f"{base}/api/trials")
    assert status == 200, trial2
    print("  found =", trial2["found"], "（False 即页面提示'未找到可锁利组合'）")

    section("5. 同一试算重复成交 -> 拒绝，盘口照旧")
    status, err = call("POST", f"{base}/api/trials/{trial_id}/execute")
    print(f"  HTTP {status}，错误码 {err['error']['code']}：{err['error']['message']}")
    assert status == 400 and err["error"]["code"] == "used"

    section("6. 重置样例 -> 新试算 -> 改单档报价 -> 确认被拒（快照失效）")
    status, _ = call("POST", f"{base}/api/book/reset")
    assert status == 200
    status, trial3 = call("POST", f"{base}/api/trials")
    assert status == 200 and trial3["found"]
    buy_leg = next(leg for leg in trial3["combo"]["legs"] if leg["side"] == "buy")
    status, updated = call(
        "PATCH",
        f"{base}/api/book/levels/{buy_leg['level_id']}",
        {"ask": buy_leg["price"] + 10},
    )
    assert status == 200
    print(f"  已把档位#{buy_leg['level_id']} 卖一价上调 10 分 -> "
          f"{buy_leg['price'] + 10} 分，旧试算快照自动失效")
    status, err = call("POST", f"{base}/api/trials/{trial3['trial_id']}/execute")
    print(f"  HTTP {status}，错误码 {err['error']['code']}：{err['error']['message']}")
    assert status == 400 and err["error"]["code"] == "stale"
    status, book = call("GET", f"{base}/api/book")
    lv = next(x for x in book["levels"] if x["level_id"] == buy_leg["level_id"])
    print(f"  拒绝后盘口保持改动后的状态：档位#{lv['level_id']} 卖一价 = {lv['ask']} 分")
    print("\n全部演示步骤通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
