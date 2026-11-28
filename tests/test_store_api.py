"""存储层与 Flask 接口集成测试：成交、拒绝、快照失效、一次性令牌。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import unittest  # noqa: E402

from app import create_app  # noqa: E402
from app.store import BookStore, StoreError, sample_levels  # noqa: E402


class StoreFlowTests(unittest.TestCase):
    def setUp(self):
        self.store = BookStore(sample_levels())

    def test_happy_path_deducts_correct_sides_and_is_one_shot(self):
        trial = self.store.create_trial()
        self.assertTrue(trial["found"])
        combo = trial["combo"]
        self.assertEqual(combo["min_profit"], 40)
        before = {lv["level_id"]: lv for lv in self.store.get_book()["levels"]}

        result = self.store.execute_trial(trial["trial_id"])
        self.assertEqual(result["status"], "filled")
        after = {lv["level_id"]: lv for lv in result["book"]["levels"]}

        for leg in combo["legs"]:
            lv_before = before[leg["level_id"]]
            lv_after = after[leg["level_id"]]
            if leg["side"] == "buy":
                self.assertEqual(lv_after["ask_size"], lv_before["ask_size"] - leg["qty"])
                self.assertEqual(lv_after["bid_size"], lv_before["bid_size"])
            else:
                self.assertEqual(lv_after["bid_size"], lv_before["bid_size"] - leg["qty"])
                self.assertEqual(lv_after["ask_size"], lv_before["ask_size"])
            # 价格本身不变
            self.assertEqual(lv_after["bid"], lv_before["bid"])
            self.assertEqual(lv_after["ask"], lv_before["ask"])

        # 同一试算只能成交一次
        with self.assertRaises(StoreError) as ctx:
            self.store.execute_trial(trial["trial_id"])
        self.assertEqual(ctx.exception.code, "used")

        # 成交记录落账
        trades = self.store.list_trades()
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["guaranteed_min_profit"], 40)

    def test_rejected_on_changed_price_book_untouched_then_succeeds_after_re_trial(self):
        trial = self.store.create_trial()
        before = self.store.get_book()

        # 对手价变化：把试算涉及档位的卖一价上调（买入腿对手价）
        target_leg = next(leg for leg in trial["combo"]["legs"] if leg["side"] == "buy")
        lid = target_leg["level_id"]
        lv = next(x for x in before["levels"] if x["level_id"] == lid)
        self.store.update_level(lid, {"ask": lv["ask"] + 5})

        with self.assertRaises(StoreError) as ctx:
            self.store.execute_trial(trial["trial_id"])
        self.assertEqual(ctx.exception.code, "stale")  # 更新盘口已令快照失效

        # 用新盘口重新试算并成交
        new_trial = self.store.create_trial()
        self.assertTrue(new_trial["found"])
        result = self.store.execute_trial(new_trial["trial_id"])
        self.assertEqual(result["status"], "filled")

    def test_rejected_on_insufficient_size_without_book_change(self):
        # 构造余量充足的试算后，在不触发快照失效的前提下无法改盘口；
        # 因此直接用小余量样例验证 insufficient 分支。
        from app.engine import Level

        store = BookStore([
            Level(0, 10000, 480, 500, 1, 1),
            Level(1, 10100, 350, 360, 1, 1),
        ])
        trial = store.create_trial()
        self.assertTrue(trial["found"])  # 单手组合，保证 20 分

        # 手工把余量改小（更新盘口会使快照失效），改用底层替换模拟"试算后被其他通道吃掉"：
        # 这里直接验证校验顺序——先失效拦截。为覆盖 insufficient，
        # 构造一个不经过 update_level 的场景：重置内部盘口但保留 trial。
        store._levels = [
            Level(0, 10000, 480, 500, 0, 1),
            Level(1, 10100, 350, 360, 1, 1),
        ]
        with self.assertRaises(StoreError) as ctx:
            store.execute_trial(trial["trial_id"])
        self.assertEqual(ctx.exception.code, "insufficient")
        # 拒绝后盘口照旧
        self.assertEqual(store.get_book()["levels"][0]["bid_size"], 0)
        self.assertEqual(store.list_trades(), [])

    def test_no_arbitrage_trial_cannot_execute(self):
        from app.engine import Level

        store = BookStore([
            Level(0, 10000, 100, 120, 5, 5),
            Level(1, 11000, 20, 30, 5, 5),
        ])
        trial = store.create_trial()
        self.assertFalse(trial["found"])
        with self.assertRaises(StoreError) as ctx:
            store.execute_trial(trial["trial_id"])
        self.assertEqual(ctx.exception.code, "validation")

    def test_validation_rules(self):
        with self.assertRaises(StoreError) as ctx:
            self.store.replace_book([])
        self.assertEqual(ctx.exception.code, "validation")

        with self.assertRaises(StoreError):
            self.store.replace_book([
                {"strike": 100, "bid": 120, "ask": 100, "bid_size": 1, "ask_size": 1}
            ])  # bid > ask

        with self.assertRaises(StoreError):
            self.store.replace_book([
                {"strike": 100, "bid": 10, "ask": 20, "bid_size": 1, "ask_size": 1},
                {"strike": 100, "bid": 10, "ask": 20, "bid_size": 1, "ask_size": 1},
            ])  # 行权价重复

    def test_concurrent_execute_only_one_fill(self):
        import threading

        trial = self.store.create_trial()
        results = []

        def worker():
            try:
                results.append(("ok", self.store.execute_trial(trial["trial_id"])))
            except StoreError as err:
                results.append(("err", err.code))

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        ok = [r for r in results if r[0] == "ok"]
        rejected = [r for r in results if r[0] == "err"]
        self.assertEqual(len(ok), 1)  # 恰好一次成交
        self.assertEqual(len(rejected), 5)
        self.assertTrue(all(code == "used" for _, code in rejected))
        self.assertEqual(len(self.store.list_trades()), 1)

    def test_update_single_level_and_invalidation(self):
        book = self.store.update_level(0, {"bid": 860, "bid_size": 9})
        lv0 = next(x for x in book["levels"] if x["level_id"] == 0)
        self.assertEqual(lv0["bid"], 860)
        self.assertEqual(lv0["bid_size"], 9)

        trial = self.store.create_trial()
        self.store.update_level(3, {"ask_size": 4})
        with self.assertRaises(StoreError) as ctx:
            self.store.execute_trial(trial["trial_id"])
        self.assertEqual(ctx.exception.code, "stale")


class FlaskApiTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = self.app.test_client()

    def test_full_http_flow(self):
        resp = self.client.get("/api/book")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.get_json()["levels"]), 6)

        resp = self.client.post("/api/trials")
        self.assertEqual(resp.status_code, 200)
        trial = resp.get_json()
        self.assertTrue(trial["found"])

        resp = self.client.post(f"/api/trials/{trial['trial_id']}/execute")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["status"], "filled")

        # 重复成交被拒
        resp = self.client.post(f"/api/trials/{trial['trial_id']}/execute")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["error"]["code"], "used")

    def test_http_rejection_on_price_change(self):
        trial = self.client.post("/api/trials").get_json()
        buy_leg = next(leg for leg in trial["combo"]["legs"] if leg["side"] == "buy")
        lv = next(
            x for x in self.client.get("/api/book").get_json()["levels"]
            if x["level_id"] == buy_leg["level_id"]
        )
        resp = self.client.patch(
            f"/api/book/levels/{buy_leg['level_id']}",
            json={"ask": lv["ask"] + 10},
        )
        self.assertEqual(resp.status_code, 200)

        resp = self.client.post(f"/api/trials/{trial['trial_id']}/execute")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["error"]["code"], "stale")

    def test_index_renders(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("期权组合锁利试算".encode(), resp.data)

    def test_reset_endpoint(self):
        self.client.patch("/api/book/levels/0", json={"bid": 1})
        resp = self.client.post("/api/book/reset")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["levels"][0]["bid"], 850)


if __name__ == "__main__":
    unittest.main(verbosity=2)
