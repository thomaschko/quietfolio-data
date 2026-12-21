# -*- coding: utf-8 -*-
import datetime as dt
import unittest

import adj_factors as A


class T(unittest.TestCase):
    def test_cash_dividend(self):
        # 現金股利 5 元(第 3 天除息):Adj Close 在除息前 = Close × 0.95
        seg = A.segments(["d1", "d2", "d3", "d4"], [95, 95, 100, 101], [100, 100, 100, 101], [0, 0, 0, 0])
        self.assertEqual(seg, [["d1", 0.95], ["d3", 1.0]])

    def test_stock_dividend(self):
        # 配股 1.1(第 3 天除權):Yahoo Close 已回溯扣配股(110 → 100),交易所原始價除權前是 110
        seg = A.segments(["d1", "d2", "d3"], [100, 100, 100], [100, 100, 100], [0, 0, 1.1])
        self.assertEqual(seg, [["d1", round(1 / 1.1, 6)], ["d3", 1.0]])
        raw_before = 110.0
        self.assertAlmostEqual(raw_before * seg[0][1], 100.0, places=3)     # 原始價 × 係數 = 還原價

    def test_sane(self):
        self.assertTrue(A.sane([["d", 0.5], ["e", 1.0]]))
        self.assertTrue(A.sane([["d", 2.0], ["e", 1.0]]))                       # 減資(股本減半)→ 舊價格 × 2
        self.assertFalse(A.sane([["d", 6.0]]))
        self.assertFalse(A.sane([]))

    def test_split_floor(self):
        # 面額 10 元 → 1 元(1 拆 10):舊價格 × 0.1;原本下限 0.15 會整檔丟掉
        seg = A.segments(["d1", "d2", "d3"], [10, 10, 10], [10, 10, 10], [0, 0, 10])
        self.assertEqual(seg, [["d1", 0.1], ["d3", 1.0]])
        self.assertTrue(A.sane(seg))
        self.assertFalse(A.sane([["d", 0.04]]))

    def test_rate_limit_retry_same_suffix(self):
        calls, waits = [], []
        seg = [["d1", 0.9], ["d2", 1.0]]

        def dl(syms, start):
            calls.append(list(syms))
            if len(calls) == 1:                      # 第一次:B 被限流、C 真的沒資料
                return "raw", {"B.TW": "YFRateLimitError('Too Many Requests. Rate limited.')", "C.TW": "possibly delisted"}
            return "raw", {}

        def parse(raw, sym):
            return None if sym.startswith("C") else seg

        st, failed, dropped, rl = A.run({"A": ".TW", "B": ".TW", "C": ".TW"}, dt.date(2026, 12, 21),
                                        download=dl, parse=parse, sleep=waits.append)
        self.assertEqual(sorted(st), ["A", "B"])
        self.assertEqual(calls[1], ["B.TW"])         # 限流的用同一個後綴重試
        self.assertIn(["C.TWO"], calls)              # 沒資料的才換後綴
        self.assertNotIn(["B.TWO"], calls)
        self.assertIn(A.RL_WAIT, waits)
        self.assertEqual(rl, 0)

    def test_rate_limit_gives_up(self):
        def dl(syms, start):
            return "raw", {s: "429 Too Many Requests" for s in syms}
        st, failed, dropped, rl = A.run({"A": ".TW"}, dt.date(2026, 12, 21), download=dl,
                                        parse=lambda r, s: None, sleep=lambda x: None)
        self.assertEqual(st, {})
        self.assertEqual(rl, 1)
        self.assertEqual(failed, 1)

    def test_merge_keeps_recent_old(self):
        today = dt.date(2026, 12, 21)
        old = {"asof": "2026-12-17", "fetched": {"OLD": "2026-11-01"},
               "stocks": {"KEEP": [["d", 0.9]], "OLD": [["d", 0.9]], "BAD": [["d", 0.9]], "GONE": [["d", 0.9]],
                          "NEW": [["d", 0.5]]}}
        fresh = {"NEW": [["d", 0.8]]}
        st, fetched, kept = A.merge(fresh, ["BAD"], old, {"KEEP", "OLD", "BAD", "NEW"}, today)
        self.assertEqual(st["NEW"], [["d", 0.8]])    # 這次抓到的優先
        self.assertIn("KEEP", st)                    # 4 天前抓到 → 沿用
        self.assertEqual(kept, {"KEEP": "2026-12-17"})
        self.assertNotIn("OLD", st)                  # 超過 KEEP_DAYS → 不沿用
        self.assertNotIn("BAD", st)                  # 這次判定不合理 → 不沿用
        self.assertNotIn("GONE", st)                 # 不在股票池
        self.assertEqual(fetched["NEW"], "2026-12-21")


if __name__ == "__main__":
    unittest.main()
