# -*- coding: utf-8 -*-
import datetime as dt
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout

import theme_page_build as B

TPE = dt.timezone(dt.timedelta(hours=8))
NOW = dt.datetime(2026, 11, 9, 22, 0, tzinfo=TPE)


def fake_rows(code, cumulative=False):
    """2023-01 起月營收(年增 10% 並加速)、季損益、現金流(累計)、本益比、收盤價"""
    rev, fs, cf, pe, px = [], [], [], [], []
    for i in range(46):                                   # 2023/01–2026/10
        y, m = 2023 + i // 12, i % 12 + 1
        rev.append({"revenue_year": y, "revenue_month": m, "revenue": 100.0 * (1.1 + 0.002 * i) ** (i / 12), "date": "x"})
    mon = {(r["revenue_year"], r["revenue_month"]): r["revenue"] for r in rev}
    cum_o = cum_c = 0
    acc = {}
    for k in range(14):                                   # 2023Q1–2026Q2
        y, q = 2023 + k // 4, k % 4 + 1
        d = dt.date(y, 3 * q, 30 if q in (2, 3) else 31).isoformat()
        r = sum(mon[(y, 3 * (q - 1) + j)] for j in (1, 2, 3))
        if q == 1:
            cum_o = cum_c = 0
            acc = {}
        single = {"Revenue": r, "GrossProfit": r * (0.40 + 0.005 * k), "OperatingIncome": r * (0.10 + 0.004 * k), "EPS": 1.0}
        for t_, v_ in single.items():
            acc[t_] = acc.get(t_, 0) + v_
            fs.append({"date": d, "type": t_, "value": acc[t_] if cumulative else v_})
        cum_o += r * 0.2
        cum_c += r * 0.05
        cf += [{"date": d, "type": "NetCashInflowFromOperatingActivities", "value": cum_o},
               {"date": d, "type": "PropertyAndPlantAndEquipment", "value": -cum_c}]
    day = dt.date(2023, 11, 1)
    while day <= dt.date(2026, 11, 9):
        if day.weekday() < 5:
            pe.append({"date": day.isoformat(), "PER": 15 + (day.toordinal() % 30) / 3})
            px.append({"date": day.isoformat(), "close": 100 + (day.toordinal() % 50), "Trading_Volume": 1000000 + day.toordinal() % 7 * 1000})
        day += dt.timedelta(days=1)
    return {"TaiwanStockMonthRevenue": rev, "TaiwanStockFinancialStatements": fs, "TaiwanStockCashFlowsStatement": cf,
            "TaiwanStockPER": pe, "TaiwanStockPrice": px}


class FakeFM:
    def __init__(self, cumulative=False, quota_after=None):
        self.used, self.calls, self.cum, self.quota_after = 0, [], cumulative, quota_after

    def get(self, ds, code, start):
        if self.quota_after is not None and self.used >= self.quota_after:
            raise B.Quota("FinMind 超過每小時額度(402)")
        self.used += 1
        self.calls.append((ds, code, start))
        if ds == "TaiwanStockInfo":
            return [{"stock_id": "4979", "stock_name": "華星光"}]
        if ds == "TaiwanStockPriceAdj":                                 # 還原價:預設當作沒有權限(真實 API 回非 200 → None)
            if not getattr(self, "adj", False):
                return None
            ds = "TaiwanStockPrice"
        rows = fake_rows(code, self.cum).get(ds)
        if rows is None:
            return None
        k = "date" if ds in ("TaiwanStockPER", "TaiwanStockPrice") else None
        return [r for r in rows if not k or r[k] >= start]


class TestBuild(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, B.OUT_DIR))
        self.w("theme_page_themes.json", {"themes": [{"id": "cpo", "name": "CPO", "radar_terms": ["CPO"], "us_groups": ["光通訊/CPO"],
                                                      "coverage": ["CPO"], "baskets": ["光通訊/CPO"], "extra": ["2884"]}]})
        self.w("margin_share_themes.json", {"themes": {"CPO": ["3081", "3163"]}})
        self.w("intl_theme_baskets.json", {"themes": {"光通訊/CPO": {"tw": ["3163", "4979"]}}})
        self.w("margin_share_classes.json", {"twse": {"industry": {"2884": "金融保險業"}}, "tpex": {"industry": {"3081": "半導體業"}}})
        self.w("daily_digest.json", {"date": "20261108", "B_preferment_themes": [{"theme": "CPO", "codes": []}]})

    def tearDown(self):
        shutil.rmtree(self.d)

    def w(self, p, o):
        with open(os.path.join(self.d, p), "w", encoding="utf-8") as f:
            json.dump(o, f, ensure_ascii=False)

    def run_(self, fm=None, mops=None):
        idx = [(dt.date(2026, 8, 1) + dt.timedelta(days=i), 20000.0) for i in range(90)]
        with redirect_stdout(io.StringIO()):
            return B.run(base=self.d, fm=fm or FakeFM(), now=NOW, mops=mops or {}, idx_px=idx)

    def theme(self):
        with open(os.path.join(self.d, B.OUT_DIR, "cpo.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_build_outputs(self):
        doc = self.run_()
        t = self.theme()
        codes = [s["code"] for s in t["stocks"]]
        self.assertEqual(sorted(codes), ["2884", "3081", "3163", "4979"])          # 去重
        s = {x["code"]: x for x in t["stocks"]}
        self.assertEqual(s["3081"]["checks"]["q1"]["state"], "g")
        self.assertEqual(s["3081"]["checks"]["q4"]["state"], "g")
        self.assertEqual(s["3081"]["checks"]["q2"]["state"], "n")                  # 沒有手動證據 → ○
        self.assertEqual(s["2884"]["checks"]["q4"]["state"], "na")                 # 金融業
        self.assertTrue(s["2884"]["checks"]["q4"]["alt"])
        self.assertEqual(s["3081"]["tier"]["tier"], "已證明")
        self.assertIsNotNone(s["3081"]["pos"])
        self.assertEqual(s["4979"]["name"], "華星光")                               # 籌碼檔沒有 → FinMind 清單補名稱
        self.assertEqual(t["evidence"]["edgar_capex"], "not_built")
        self.assertEqual(t["evidence"]["us"], "not_built")                          # 沒有 us_tw_resonance.json
        self.assertTrue(t["evidence"]["has"])                                       # 雷達命中 CPO
        for fn in os.listdir(os.path.join(self.d, B.OUT_DIR)):
            if fn.endswith(".json"):
                with open(os.path.join(self.d, B.OUT_DIR, fn), encoding="utf-8") as f:
                    self.assertLessEqual(len(f.read()), 45000)
        self.assertEqual(doc["themes"][0]["tiers"].get("已證明"), 3)
        for w in ("買進", "賣出", "目標價", "推薦"):
            self.assertNotIn(w, json.dumps(t, ensure_ascii=False))

    def test_cache_avoids_refetch(self):
        self.run_()
        fm = FakeFM()
        self.run_(fm)
        self.assertFalse([c for c in fm.calls if c[0] in ("TaiwanStockMonthRevenue", "TaiwanStockFinancialStatements")])
        self.assertFalse([c for c in fm.calls if c[0] == "TaiwanStockPER"])        # 同一天不重抓

    def test_cumulative_income_detected(self):
        self.run_(FakeFM(cumulative=True))
        s = {x["code"]: x for x in self.theme()["stocks"]}
        self.assertTrue(s["3081"]["income_cumulative"])
        self.assertEqual(s["3081"]["checks"]["q4"]["state"], "g")                  # 換算單季後仍正確

    def test_quota_uses_cache_and_continues(self):
        self.run_(FakeFM(quota_after=3))
        with open(os.path.join(self.d, B.OUT_DIR, "index.json"), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertIn("402", doc["log"]["stopped"])
        self.assertEqual(len(self.theme()["stocks"]), 4)                            # 抓不到的標資料不足,不中斷

    def test_mops_supplement_unit_check(self):
        cache = {"rev": [[2026, 7, 100.0], [2026, 8, 100.0], [2026, 9, 100.0]], "fin": []}
        ok = B.mops_supplement(cache, "1", {"1": {"year": 2026, "q": 3, "revenue": 0.3, "gross": 0.12, "op": 0.03, "eps": 1}})
        self.assertEqual(ok, "added")
        self.assertAlmostEqual(cache["fin"][0][2], 300.0)
        cache = {"rev": [[2026, 7, 100.0], [2026, 8, 100.0], [2026, 9, 100.0]], "fin": []}
        bad = B.mops_supplement(cache, "1", {"1": {"year": 2026, "q": 3, "revenue": 300.0, "gross": 1, "op": 1, "eps": 1}})
        self.assertTrue(bad.startswith("unit_mismatch"))
        self.assertEqual(cache["fin"], [])

    def test_missing_token_stops(self):
        old = os.environ.pop("FINMIND_TOKEN", None)
        try:
            with self.assertRaises(SystemExit):
                B.run(base=self.d, now=NOW, mops={}, idx_px=[])
        finally:
            if old is not None:
                os.environ["FINMIND_TOKEN"] = old

    def test_sheet_export(self):
        self.w("theme_notes_export.json", {
            "generated": "2026-11-09T10:00:00+08:00",
            "themes": {"cpo": {"name": "CPO 共同封裝光學", "who_pays": "雲端業者 AI 資本支出", "edited": "2026-11-09"},
                       "newt": {"name": "新題材"}},
            "theme_stocks": {"cpo": [{"code": "3081", "status": "追蹤中", "tier_override": "開始出現", "override_reason": "等 Q4 財報"},
                                     {"code": "4979", "status": "追蹤中"}, {"code": "3163", "status": "移除"}]},
            "evidence": {"3081": [{"q": "2", "target_year": 2027, "date": "2026-10-01", "eps": 10, "source": "券商A"},
                                  {"q": "2", "target_year": 2027, "date": "2026-11-01", "eps": 12, "source": "券商B"},
                                  {"q": "8", "content": "產能吃緊", "source": "法說", "date": "2026-11-01"}]},
            "kill": [{"code": "3081", "version": 1, "idx": 1, "created": "2026-11-09", "condition": "月營收年增連 2 月 < 0",
                      "metric": "rev_yoy_neg", "threshold": 2, "check": "每月 10 日", "mode": "自動"},
                     {"code": "3081", "version": 1, "idx": 2, "created": "2026-11-09", "condition": "主要客戶下修資本支出",
                      "check": "財報季", "mode": "手動"}],
            "pending": [["theme_notes_kill", 5, "缺 門檻"]]})
        doc = self.run_()
        t = self.theme()
        self.assertEqual(t["theme"]["notes"]["who_pays"], "雲端業者 AI 資本支出")
        self.assertNotIn("_sheet_stocks", t["theme"])
        s = {x["code"]: x for x in t["stocks"]}
        self.assertEqual(sorted(s), ["3081", "4979"])                       # Sheet 為準;移除不列入
        self.assertEqual(s["3081"]["checks"]["q2"]["state"], "g")             # 同年度兩個日期的預估上修
        self.assertEqual((s["3081"]["tier"]["tier"], s["3081"]["tier"]["mech_tier"]), ("開始出現", "已證明"))
        self.assertEqual(s["3081"]["manual_evidence"][0]["content"], "產能吃緊")
        res = [c["result"]["status"] for c in s["3081"]["kill"]["current"]]
        self.assertEqual(res, ["not_triggered", "manual"])
        idx = {x["id"]: x for x in doc["themes"]}
        self.assertEqual(idx["cpo"]["kill"], {"triggered": 0, "pending": 1})   # 4979 追蹤中但沒寫認錯條件
        self.assertIn("newt", idx)
        self.assertEqual(doc["sheet"]["pending"][0][2], "缺 門檻")

    def test_margin_crowd_own_stocks(self):
        import gzip
        os.makedirs(os.path.join(self.d, "margin_hist"))
        rows = ["date,market,code,margin_lots,close"]
        for i in range(130):
            day = (dt.date(2026, 1, 1) + dt.timedelta(days=i)).isoformat()
            big = 1000 if i < 129 else 5000                       # 最後一天 A 融資暴增
            rows += ["%s,twse,A,%d,10" % (day, big), "%s,twse,B,%d,10" % (day, 1000 - i), "%s,twse,Z,%d,100" % (day, 10000)]
        with gzip.open(os.path.join(self.d, "margin_hist", "2026.csv.gz"), "wt", encoding="utf-8") as f:
            f.write("\n".join(rows) + "\n")
        out = B.theme_margin_crowd({"t": ["A", "B"]}, self.d)["t"]
        self.assertEqual(out["n_days"], 130)
        self.assertGreater(out["share_pctile"], 90)
        self.assertEqual(out["stock_n"], 2)
        self.assertEqual(out["stock_lots_hi_n"], 1)                 # A 在自己歷史高檔、B 在低檔
        self.assertEqual(out["stock_lots_pctile_median"], round((100 - 0.4 + 0.4) / 2, 1))

    def test_margin_crowd_skips_day_without_tpex(self):
        """2026-12-08:最新一天只有上市(上櫃還沒公布)→ 用兩市場都到齊的前一天,不漏掉上櫃股"""
        import gzip
        os.makedirs(os.path.join(self.d, "margin_hist"))
        rows = ["date,market,code,margin_lots,close"]
        for i in range(131):
            day = (dt.date(2026, 1, 1) + dt.timedelta(days=i)).isoformat()
            rows += ["%s,twse,A,%d,10" % (day, 1000)]
            if i < 130:                                           # 最後一天上櫃還沒進來
                rows += ["%s,tpex,B,%d,10" % (day, 5000 if i == 129 else 1000)]
        with gzip.open(os.path.join(self.d, "margin_hist", "2026.csv.gz"), "wt", encoding="utf-8") as f:
            f.write("\n".join(rows) + "\n")
        out = B.theme_margin_crowd({"t": ["A", "B"]}, self.d)["t"]
        self.assertEqual(out["asof"], (dt.date(2026, 1, 1) + dt.timedelta(days=129)).isoformat())
        self.assertEqual(out["stock_n"], 2)
        self.assertEqual(out["lots"], 6000)                         # 上櫃 B 有算進來
        self.assertEqual(out["stock_lots_hi_n"], 1)

    def test_adjust_px(self):
        d = [dt.date(2026, 7, i) for i in range(1, 6)]
        rows = list(zip(d, [110.0, 110.0, 100.0, 100.0, 101.0]))
        seg = [(dt.date(2026, 6, 1), 0.9), (dt.date(2026, 7, 3), 1.0)]           # 7/3 除權
        self.assertEqual([round(v, 2) for _, v in B.adjust_px(rows, seg)], [99.0, 99.0, 100.0, 100.0, 101.0])
        self.assertEqual(B.adjust_px(rows, None), rows)
        late = [(dt.date(2026, 8, 1), 1.0)]                                      # 早於第一段 → 用第一段
        self.assertEqual(B.adjust_px(rows, late)[0][1], 110.0)

    def test_volume_cache(self):
        fm = FakeFM()
        cache = {"px": [["2026-11-06", 100.0]], "meta": {}}                       # 舊快取:有收盤價、沒有成交量
        B.refresh_cache("3081", fm, dt.date(2026, 11, 9), cache)
        px_call = [c for c in fm.calls if c[0] == "TaiwanStockPrice"][0]
        self.assertLess(px_call[2], "2024-01-01")                                 # 整段重抓一次
        self.assertGreater(len(cache["vol"]), 500)
        self.assertEqual(cache["vol"][-1][1], round((1000000 + dt.date.fromisoformat(cache["vol"][-1][0]).toordinal() % 7 * 1000) / 1000))
        fm2 = FakeFM()
        B.refresh_cache("3081", fm2, dt.date(2026, 11, 10), cache)
        self.assertGreater([c for c in fm2.calls if c[0] == "TaiwanStockPrice"][0][2], "2026-11-01")   # 之後增量

    def test_failed_fetch_retried_same_day(self):
        class NoneFM(FakeFM):
            def get(self, ds, code, start):
                self.calls.append((ds, code, start))
                return None                                                     # 沒拿到回應
        day = dt.date(2026, 11, 16)
        cache = {"px": [["2026-11-13", 100.0]], "meta": {}}
        B.refresh_cache("3081", NoneFM(), day, cache)
        self.assertNotEqual(cache["meta"].get("px_try"), day.isoformat())       # 不記成「今天已試過」
        self.assertEqual(cache["meta"]["px_fail"], [day.isoformat(), 1])
        fm = FakeFM()
        B.refresh_cache("3081", fm, day, cache)                                 # 同日重跑 → 補抓成功
        self.assertTrue([c for c in fm.calls if c[0] == "TaiwanStockPrice"])
        self.assertEqual(cache["meta"]["px_try"], day.isoformat())
        self.assertNotIn("px_fail", cache["meta"])
        self.assertTrue(cache.get("vol"))
        cache2 = {"px": [["2026-11-13", 100.0]], "meta": {}}
        for _ in range(B.TRY_MAX_FAILS):
            B.refresh_cache("3081", NoneFM(), day, cache2)
        fm3 = NoneFM()
        B.refresh_cache("3081", fm3, day, cache2)                                # 同日失敗達上限 → 不再浪費額度
        self.assertFalse([c for c in fm3.calls if c[0] == "TaiwanStockPrice"])

    def test_tech_state(self):
        d0 = dt.date(2026, 1, 1)
        days = [d0 + dt.timedelta(days=i) for i in range(130)]
        up = [(d, 100 + i) for i, d in enumerate(days)]                              # 一路上漲 → 多頭排列
        vol = [(d, 1000 if i < 125 else 2000) for i, d in enumerate(days)]           # 最後 5 天量加倍 → 量增
        t = B.tech_state(up, vol)
        self.assertEqual((t["trend"], t["vol_label"], t["ma_above"]), ("多頭排列", "量增", [True, True, True]))
        self.assertGreater(t["vol_ratio"], 1.5)
        down = [(d, 300 - i) for i, d in enumerate(days)]
        self.assertEqual(B.tech_state(down, vol)["trend"], "空頭排列")
        zig = [(d, 100 + (5 if i % 2 else -5) + (2000 if False else 0)) for i, d in enumerate(days)]
        zvol = [(d, 3000 if i % 2 else 1000) for i, d in enumerate(days)]           # 漲的日子量大
        tz = B.tech_state(zig, zvol)
        self.assertEqual(tz["trend"], "整理")
        self.assertEqual(tz["updown"], 3.0)
        self.assertIsNone(B.tech_state(up[:50], vol))                                 # 資料不足 120 日
        self.assertNotIn("vol_ratio", B.tech_state(up, []))                           # 沒有成交量 → 只有均線
        agg = B.theme_tech([{"tech": t}, {"tech": B.tech_state(down, vol)}, {}])
        self.assertEqual((agg["n"], agg["bull"], agg["bear"], agg["vol_up"]), (2, 1, 1, 2))

    def test_eq_weight_index(self):
        d = [dt.date(2026, 11, i) for i in range(2, 6)]
        px = {"A": list(zip(d, [100, 110, 110, 99])), "B": list(zip(d, [50, 50, 55, 55])),
              "C": list(zip(d, [10, 10, 5, 5]))}                                  # C 第 3 天 −50%:股本變動,不計入
        idx = B.eq_weight_index(px, min_n=2)
        self.assertEqual([x[0] for x in idx], d[1:])
        self.assertAlmostEqual(idx[0][1], 100 * (1 + (0.10 + 0 + 0) / 3), places=3)
        self.assertAlmostEqual(idx[1][1], idx[0][1] * (1 + (0 + 0.10) / 2), places=3)   # C 那天排除
        self.assertEqual(B.eq_weight_index(px, min_n=4), [])

    def test_chain_pos(self):
        ai = {"date": "2026-11-12", "roles": {"2330": {"pos": "中游", "link": "晶圓代工", "what": "代工", "core": True}}}
        self.assertEqual(B.chain_pos("2330", None, ai, {"2330": "CoWoS:上游"}),
                         {"pos": "中游", "link": "晶圓代工", "what": "代工", "core": True, "src": "AI 草稿", "date": "2026-11-12", "cov": "CoWoS:上游"})
        self.assertEqual(B.chain_pos("2330", {"segment": "下游 伺服器"}, ai, {})["src"], "手動")       # Sheet 手動優先
        self.assertEqual(B.chain_pos("2330", {"segment": "下游 伺服器"}, ai, {})["pos"], "下游")
        self.assertEqual(B.chain_pos("1111", None, ai, {}), {})

    def test_herd(self):
        self.w("chip_structure_full.json", {"tdcc_asof": "2026-11-06", "stocks": {
            "A": {"d1": [-0.5, 0.8, 100], "w": [["11-06", 50, 40, 1100]]},
            "B": {"d1": [0.3, -0.2, -10], "w": [["11-06", 50, 40, 990]]}}})
        self.w("consensus.json", {"lev_inst": {"lists": {"margin_up_inst_sell": [["A"]]}}, "window": {"t": "2026-11-11"}})
        h = B.theme_herd(["A", "B", "C"], self.d)
        self.assertEqual((h["n"], h["herd_n"], h["margin_up_inst_sell_n"]), (2, 1, 1))
        self.assertEqual(h["holders_chg_pct"], round(90 / 2000 * 100, 2))

    def test_semiannual_note(self):
        cache = {"fin": [[2025, 2, 1, 1, 1, 1, "finmind"], [2025, 4, 1, 1, 1, 1, "finmind"]]}
        s = B.build_stock("9999", "x", cache, NOW.date(), None, True, {"active": False}, [])
        self.assertIn("半年報", s["note"])

    def test_paging(self):
        big = {"id": "x", "name": "x"}
        stocks = [{"code": "%04d" % i, "pad": "z" * 3000} for i in range(40)]
        files = B.write_theme(big, {"stocks": stocks}, self.d)
        self.assertGreater(len(files), 1)
        n = 0
        for fn in files:
            with open(os.path.join(self.d, B.OUT_DIR, fn), encoding="utf-8") as f:
                txt = f.read()
            self.assertLessEqual(len(txt), 45000)
            n += len(json.loads(txt)["stocks"])
        self.assertEqual(n, 40)


if __name__ == "__main__":
    unittest.main()


def test_value_range_and_price_index():
    import datetime as dt
    import theme_page_build as T
    r = T.value_range([("d%02d" % i, v) for i, v in enumerate([10, 12, 8, 11, 9, 10])])
    assert r["hi"] == 12 and r["lo"] == 8 and r["cur"] == 10 and r["pos"] == 0.5
    assert r["from_hi_pct"] == round((10 / 12 - 1) * 100, 1) and r["from_lo_pct"] == 25.0
    assert T.value_range([("a", 1), ("b", 2)]) is None                     # 不足 5 筆不給
    assert len(T.value_range([(i, i) for i in range(100)])["from"].split()) == 1 and T.value_range([(i, i) for i in range(100)])["days"] == 60
    d = [dt.date(2026, 11, k) for k in (2, 3, 4)]
    idx = T.theme_price_index({"A": [(d[0], 10), (d[1], 11), (d[2], 12)], "B": [(d[0], 20), (d[1], 18), (d[2], 20)]})
    assert [round(v, 1) for _, v in idx] == [100.0, 100.0, 110.0]          # 每檔以第一天 = 100,等權平均
