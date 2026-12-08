# -*- coding: utf-8 -*-
import datetime as dt
import json
import os
import shutil
import tempfile
import unittest

import theme_auto as A

MAP = {"fixed": ["cpo"], "max_themes": 3, "max_stocks_per_theme": 3, "themes": {
    "cpo": {"name": "CPO", "aliases": ["CPO", "矽光子"], "coverage": ["CPO"], "baskets": [], "us_groups": ["光通訊/CPO"]},
    "memory": {"name": "記憶體", "aliases": ["HBM", "DRAM", "南亞科"], "coverage": [], "baskets": ["記憶體"], "us_groups": []},
    "robot": {"name": "機器人", "aliases": ["人形機器人"], "coverage": [], "baskets": [], "us_groups": []},
    "quiet": {"name": "安靜題材", "aliases": ["安靜"], "coverage": [], "baskets": ["x"], "us_groups": []}}}


class FakeChain:
    def __init__(self, out):
        self.out, self.calls = out, 0
        self.available = ["fake"]

    def ask_json(self, system, user):
        self.calls += 1
        return self.out, "fake"


class TestAuto(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.w("theme_auto_map.json", MAP)
        self.w("margin_share_themes.json", {"themes": {"CPO": ["3081", "3163", "4979", "6442"]}})
        self.w("intl_theme_baskets.json", {"themes": {"記憶體": {"tw": ["2408", "2344"]}, "x": {"tw": ["1101"]}}})
        self.w("daily_digest.json", {"date": "20261109",
                                     "B_preferment_themes": [{"theme": "CPO", "codes": ["9999"], "ratio": 1.5}],
                                     "D_surge_themes": [{"theme": "DRAM", "codes": ["2408"], "ratio": 2.1},
                                                        {"theme": "人形機器人", "codes": [], "ratio": 1.5},
                                                        {"theme": "金管會", "codes": [], "ratio": 3}],
                                     "G_cross_confirmed": [{"theme": "HBM", "dual_confirmed": True}],
                                     "E_new_candidates": [{"term": "南亞科", "stocks": ["2408"]}]})
        self.w("us_tw_resonance.json", {"groups": [{"g": "光通訊/CPO", "label": "共振", "pr_n30": 20, "tr_cur": 11}]})
        self.w("chip_structure_full.json", {"stocks": {}})
        self.w("consensus.json", {})

    def tearDown(self):
        shutil.rmtree(self.d)

    def w(self, p, o):
        with open(os.path.join(self.d, p), "w", encoding="utf-8") as f:
            json.dump(o, f, ensure_ascii=False)

    def test_select(self):
        th, meta = A.select_themes(self.d, dt.date(2026, 11, 9))
        ids = [t["id"] for t in th]
        self.assertEqual(ids, ["cpo", "memory", "robot"])                     # 固定 + 依熱度;沒有訊號的不選
        t = {x["id"]: x for x in th}
        self.assertEqual(set(t["memory"]["auto"]["signals"]), {"surge", "dual", "new"})
        self.assertEqual(t["memory"]["auto"]["heat"], 1)                       # 暴增 + 雙邊 + 新題材 都屬雷達 → 1 類(2026-11-15)
        self.assertEqual(t["memory"]["auto"]["heat_groups"], ["雷達"])
        self.assertEqual(t["cpo"]["auto"]["heat"], 2)                          # 雷達(發酵前)+ 美股共振
        self.assertEqual(t["cpo"]["auto"]["heat_groups"], ["雷達", "美股"])
        self.assertEqual(len(t["cpo"]["_auto_stocks"]), 3)                     # 每題材上限
        self.assertEqual(t["cpo"]["_auto_stocks"][0][1], "My-TW-Coverage CPO")     # 沒有籃子 → Coverage 優先
        self.assertEqual(t["memory"]["_auto_stocks"][0], ("2408", "題材籃子 記憶體"))   # 有籃子 → 核心公司優先
        self.assertIn("金管會", meta["unmatched"])                              # 對不到的詞列出,不發明題材
        self.assertEqual(t["cpo"]["auto"]["streak_days"], 1)

    def test_state_with_only_social_has_no_days(self):
        """2026-12-08:auto_state 裡只有 social 的題材紀錄(社群訊號先寫入)→ 不可 KeyError: 'days'"""
        os.makedirs(os.path.join(self.d, A.AUTO_DIR), exist_ok=True)
        self.w(os.path.join(A.AUTO_DIR, "auto_state.json"),
               {"memory": {"social": {"2026-11-08": 1}}, "cpo": {"social": {"2026-11-08": 2}}})
        th, _ = A.select_themes(self.d, dt.date(2026, 11, 9))
        self.assertIn("memory", [t["id"] for t in th])

    def test_streak(self):
        A.select_themes(self.d, dt.date(2026, 11, 6))
        dg = json.load(open(os.path.join(self.d, "daily_digest.json"), encoding="utf-8"))
        for day in ("20261106", "20261109"):                                   # 週五、下週一(週末不中斷)
            dg["date"] = day
            self.w("daily_digest.json", dg)
            th, _ = A.select_themes(self.d)
        self.assertEqual({x["id"]: x for x in th}["cpo"]["auto"]["streak_days"], 2)

    def test_match_terms(self):
        tmap = MAP["themes"]
        self.assertEqual(A.match_terms("cpo", tmap), ["cpo"])
        self.assertEqual(A.match_terms("HBM4E 供應", tmap), ["memory"])
        self.assertEqual(A.match_terms("IC", tmap), [])
        # 完全等於別名者優先,不再以子字串另歸其他題材
        tm = {"ai_server": {"name": "AI 伺服器", "aliases": ["資料中心", "data center"]},
              "space_compute": {"name": "太空算力", "aliases": ["太空資料中心", "orbital data center"]}}
        self.assertEqual(A.match_terms("太空資料中心", tm), ["space_compute"])
        self.assertEqual(A.match_terms("orbital data center", tm), ["space_compute"])
        self.assertEqual(A.match_terms("AI 資料中心需求", tm), ["ai_server"])

    def test_real_map_space_terms(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "theme_auto_map.json"), encoding="utf-8") as f:
            tmap = json.load(f)["themes"]
        for term, want in [("太空資料中心", ["space_compute"]), ("軌道資料中心", ["space_compute"]), ("Kessel", ["pcb"]),
                           ("中板", ["pcb"]), ("快接頭", ["liquid_cool"]), ("HJT", ["solar"]), ("砷化鎵太陽能", ["solar"]),
                           ("星間雷射", ["space_compute"]), ("TeraWave", ["space_compute"]), ("Project Sunrise", ["space_compute"]),
                           ("Starcloud", ["space_compute"]), ("Amazon Leo", ["leo_sat"])]:
            self.assertEqual(A.match_terms(term, tmap), want, term)
        for tid, d in tmap.items():
            self.assertLessEqual(len(d.get("extra") or []), 12, tid)

    def test_ai_notes_validate_and_cache(self):
        os.makedirs(os.path.join(self.d, "prompts"))
        with open(os.path.join(self.d, "prompts", "theme_three_sentences.md"), "w", encoding="utf-8") as f:
            f.write("prompt")
        th, _ = A.select_themes(self.d, dt.date(2026, 11, 9))
        good = {"who_pays": "雲端業者", "bottleneck": "光引擎", "revenue_path": "出貨", "chain": ["雲端", "交換器", "光引擎"], "segment": "光引擎"}
        ch = FakeChain(good)
        notes = A.draft_notes(th, {}, self.d, dt.date(2026, 11, 9), chain=ch)
        self.assertEqual(notes["cpo"]["chain"], "雲端 → 交換器 → 光引擎")
        self.assertEqual(ch.calls, 3)
        ch2 = FakeChain(good)
        A.draft_notes(th, {}, self.d, dt.date(2026, 11, 10), chain=ch2)
        self.assertEqual(ch2.calls, 0)                                         # 輸入沒變、7 天內不重算
        bad = FakeChain(dict(good, who_pays="建議買進"))
        A.draft_notes(th, {}, self.d, dt.date(2026, 11, 20), chain=bad)
        notes = json.load(open(os.path.join(self.d, "theme_page", "ai_notes.json"), encoding="utf-8"))
        self.assertEqual(notes["cpo"]["who_pays"], "雲端業者")                 # 含禁用字眼 → 丟棄,保留舊稿

    def test_auto_kill_append_only(self):
        rows = A.auto_kill({"3081": "已證明", "3163": "只有故事"}, self.d, dt.date(2026, 11, 9))
        self.assertEqual([r["code"] for r in rows], ["3081", "3081"])
        self.assertTrue(all(r["version"] == 0 and r["source"] == "系統預設" for r in rows))
        rows2 = A.auto_kill({"3081": "只有故事", "3163": "開始出現"}, self.d, dt.date(2026, 11, 10))
        self.assertEqual(rows2[:2], rows)                                      # 舊列不變
        self.assertEqual(len(rows2), 4)


class TestLifecycle(unittest.TestCase):
    def px(self, closes, start=dt.date(2026, 8, 1)):
        return [(start + dt.timedelta(days=i), c) for i, c in enumerate(closes)]

    def test_stages(self):
        flat = {c: self.px([100.0] * 60) for c in "ABC"}
        idx = self.px([100.0] * 60)
        auto = {"first_seen": "2026-09-20", "days_on": 3, "heat": 2, "heat_hist": [["d1", 2], ["d2", 2]]}
        lc = A.lifecycle(auto, flat, idx, None, tracking_start="2026-09-01")
        self.assertEqual(lc["stage"], "萌芽")
        lc = A.lifecycle(auto, flat, idx, None, tracking_start="2026-09-20")     # 追蹤開始當天就有 → 不判萌芽
        self.assertEqual((lc["stage"], lc["since_tracking_start"]), ("發酵", True))
        self.assertEqual(A.lifecycle(auto, flat, idx, 95, "2026-09-01")["stage"], "擁擠")
        up = {c: self.px([100.0] * 40 + [100 + 2.0 * i for i in range(1, 21)]) for c in "ABC"}   # 近 20 日 +40%,貼近高點
        self.assertEqual(A.lifecycle(auto, up, idx, None, "2026-09-01")["stage"], "擁擠")
        down = {c: self.px([100.0] * 40 + [100 - 1.0 * i for i in range(1, 21)]) for c in "ABC"}
        cool = dict(auto, heat=1, heat_hist=[["d%d" % i, 3] for i in range(5)] + [["d9", 1]])
        lc = A.lifecycle(cool, down, idx, None, "2026-09-01")
        self.assertEqual((lc["stage"], lc["heat_trend"]), ("降溫", -2.0))
        self.assertEqual(lc["above20"], 0.0)
        self.assertEqual(A.lifecycle(auto, {"A": flat["A"]}, idx)["stage"], "資料不足")
        self.assertEqual(A.lifecycle(auto, down, idx, None, "2026-09-20")["stage"], "回檔中")   # 訊號沒減少、價格回落
        idx_down = self.px([100.0] * 40 + [100 - 1.5 * i for i in range(1, 21)])               # 大盤近 20 日 −30%
        lc = A.lifecycle(auto, down, idx_down, None, "2026-09-20")
        self.assertEqual((lc["rel_label"], round(lc["rel20"], 1)), ("抗跌", 10.0))               # 題材 −20% vs 大盤 −30%
        self.assertEqual(A.lifecycle(auto, down, idx, None, "2026-09-20")["rel_label"], "較弱")
        lc = A.lifecycle(auto, down, idx, None, "2026-09-20", ref_px=idx_down, bench="題材股等權")
        self.assertEqual((lc["bench"], lc["taiex_ret20"]), ("題材股等權", -0.3))               # 加權指數只當參考

    def test_roles(self):
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, "prompts"))
            shutil.copy(os.path.join(os.path.dirname(os.path.abspath(A.__file__)), "prompts", "theme_stock_roles.md"), os.path.join(d, "prompts"))
            out = {"stocks": [{"code": "2330", "pos": "中游", "link": "晶圓代工", "what": "先進製程代工", "core": True},
                              {"code": "9999", "pos": "上游", "link": "x", "what": "y"},              # 不在清單 → 丟掉
                              {"code": "2454", "pos": "核心", "link": "x", "what": "y"},              # pos 不合法 → 丟掉
                              {"code": "3661", "pos": "上游", "link": "IP", "what": "營收占 40% 來自 ASIC"},   # 含百分比 → 丟掉
                              {"code": "3443", "pos": "未判斷", "link": "", "what": "", "core": True}]}
            biz = {"stocks": {c: {"name": c, "industry": "Semiconductors", "biz": "業務 " + c} for c in ("2330", "2454", "3661", "3443")}}
            with open(os.path.join(d, "coverage_business.json"), "w", encoding="utf-8") as f:
                json.dump(biz, f)
            th = [{"id": "asic", "name": "ASIC", "_auto_stocks": [("2330", "a"), ("2454", "b"), ("3661", "c"), ("3443", "d"), ("8888", "e")]}]
            fc = FakeChain(out)
            r = A.draft_roles(th, {}, {"asic": {"chain": "雲端 → ASIC → 晶圓代工"}}, None, d, dt.date(2026, 11, 12), chain=fc, pause=0)
            self.assertEqual(sorted(r["asic"]["roles"]), ["2330", "3443"])
            self.assertEqual((r["asic"]["roles"]["2330"]["core"], r["asic"]["roles"]["3443"]["core"]), (True, False))
            A.draft_roles(th, {}, {"asic": {"chain": "雲端 → ASIC → 晶圓代工"}}, None, d, dt.date(2026, 11, 13), chain=fc, pause=0)
            self.assertEqual(fc.calls, 1)                                       # 輸入沒變、7 天內 → 用快取
            with open(os.path.join(d, "theme_page", "ai_roles.json"), "w", encoding="utf-8") as f:
                json.dump({"old": {"date": "2026-11-12", "hash": "x", "roles": {"1": {}}}}, f)
            A.draft_roles([], {}, {}, None, d, dt.date(2026, 11, 12), chain=fc, pause=0)
            with open(os.path.join(d, "theme_page", "ai_roles.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f), {})                              # 沒有版本號的舊分類 → 丟掉
            fc2 = FakeChain({"stocks": [{"code": "8888", "pos": "上游", "link": "x", "what": "y"}]})
            r = A.draft_roles([{"id": "z", "name": "Z", "_auto_stocks": [("8888", "e")]}], {}, {}, None, d, dt.date(2026, 11, 12), chain=fc2, pause=0)
            self.assertEqual((fc2.calls, r), (0, {}))                           # 沒有業務簡介 → 不問 AI
        finally:
            shutil.rmtree(d)

    def test_theme_exit(self):
        d = tempfile.mkdtemp()
        try:
            hh = lambda xs: {"heat_hist": [["d%d" % i, x] for i, x in enumerate(xs)]}
            r = A.theme_exit("cpo", hh([4, 4, 3, 3, 2, 2]), {"above20": 0.3, "crowd_pctile": 95}, d, dt.date(2026, 11, 12))
            self.assertEqual([c["status"] for c in r["conds"]], ["triggered"] * 3)
            self.assertEqual((r["triggered"], r["conds"][0]["since"], r["version"]), (3, "2026-11-12", 0))
            r = A.theme_exit("cpo", hh([4, 4, 3, 3, 2, 2]), {"above20": 0.6, "crowd_pctile": 50}, d, dt.date(2026, 11, 13))
            self.assertEqual(r["conds"][0]["since"], "2026-11-12")          # 連續觸發 → 起始日不變
            self.assertEqual([c["status"] for c in r["conds"][1:]], ["not_triggered"] * 2)
            self.assertEqual(r["created"], "2026-11-12")
            r = A.theme_exit("x", hh([2, 3, 3, 3, 3, 3]), {}, d)            # 有增加、或持平 → 不觸發;沒有資料 → 資料不足
            self.assertEqual([c["status"] for c in r["conds"]], ["not_triggered", "insufficient", "insufficient"])
            self.assertEqual(A.theme_exit("y", hh([3, 2]), {}, d)["conds"][0]["status"], "insufficient")
        finally:
            shutil.rmtree(d)

    def test_exclude_extra(self):
        d = tempfile.mkdtemp()
        try:
            mp = json.loads(json.dumps(MAP))
            mp["themes"]["cpo"].update(exclude=["2"], extra=["9"])
            for f, o in (("theme_auto_map.json", mp), ("daily_digest.json", {"date": "20261109", "D_surge_themes": [{"theme": "CPO", "ratio": 2}]}),
                         ("margin_share_themes.json", {"themes": {"CPO": ["1", "2"]}}), ("intl_theme_baskets.json", {"themes": {}}),
                         ("us_tw_resonance.json", {}), ("chip_structure_full.json", {"stocks": {}}), ("consensus.json", {})):
                with open(os.path.join(d, f), "w", encoding="utf-8") as fh:
                    json.dump(o, fh, ensure_ascii=False)
            th, _ = A.select_themes(d, dt.date(2026, 11, 9))
            cpo = [x for x in th if x["id"] == "cpo"][0]
            self.assertEqual([list(x) for x in cpo["_auto_stocks"]], [["9", "對照表指定"], ["1", "My-TW-Coverage CPO"]])
        finally:
            shutil.rmtree(d)

    def test_industries(self):
        d = tempfile.mkdtemp()
        try:
            mp = json.loads(json.dumps(MAP))
            mp["themes"]["cpo"].update(industries=["Solar"], coverage=[])
            for f, o in (("theme_auto_map.json", mp), ("daily_digest.json", {"date": "20261109", "D_surge_themes": [{"theme": "CPO", "ratio": 2}]}),
                         ("margin_share_themes.json", {"themes": {}}), ("intl_theme_baskets.json", {"themes": {}}),
                         ("coverage_business.json", {"stocks": {"6443": {"industry": "Solar"}, "3576": {"industry": "Solar"}, "2330": {"industry": "Semiconductors"}}}),
                         ("us_tw_resonance.json", {}), ("chip_structure_full.json", {"stocks": {}}), ("consensus.json", {})):
                with open(os.path.join(d, f), "w", encoding="utf-8") as fh:
                    json.dump(o, fh, ensure_ascii=False)
            th, _ = A.select_themes(d, dt.date(2026, 11, 9))
            cpo = [x for x in th if x["id"] == "cpo"][0]
            self.assertEqual([c for c, _ in cpo["_auto_stocks"]], ["3576", "6443"])
            self.assertEqual(cpo["_auto_stocks"][0][1], "My-TW-Coverage 產業 Solar")
        finally:
            shutil.rmtree(d)

    def test_heat_history_saved(self):
        d = tempfile.mkdtemp()
        try:
            for f, o in (("theme_auto_map.json", MAP), ("daily_digest.json", {"date": "20261109", "D_surge_themes": [{"theme": "CPO", "ratio": 2}]}),
                         ("margin_share_themes.json", {"themes": {"CPO": ["1", "2"]}}), ("intl_theme_baskets.json", {"themes": {}}),
                         ("us_tw_resonance.json", {}), ("chip_structure_full.json", {"stocks": {}}), ("consensus.json", {})):
                with open(os.path.join(d, f), "w", encoding="utf-8") as fh:
                    json.dump(o, fh, ensure_ascii=False)
            th, _ = A.select_themes(d, dt.date(2026, 11, 9))
            self.assertEqual(th[0]["auto"]["heat_hist"], [["2026-11-09", 1]] if isinstance(th[0]["auto"]["heat_hist"][0], list) else [("2026-11-09", 1)])
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()



def test_cyber_module_surge_signal():
    import theme_auto as TA
    tmap = {"cyber": {"name": "資安", "aliases": ["資安", "PQC", "後量子密碼"]}}
    dg = {"cyber": {"surge_ratio": 1.6, "z": 2.4, "beneficiaries": [{"code": "7765"}, {"code": "6690"}]}}
    hits, codes, ratio, _ = TA.radar_hits(dg, tmap)
    assert hits["cyber"]["surge"] == ["資安"] and codes["cyber"] == ["7765", "6690"] and ratio["cyber"] == 1.6
    hits, _, _, _ = TA.radar_hits({"cyber": {"surge_ratio": 1.6, "z": 1.2}}, tmap)
    assert "cyber" not in hits                                   # z 不夠 → 不算暴增
    assert TA.match_terms("PQC晶片", tmap) == ["cyber"] and TA.match_terms("資安署", tmap) == []


def test_match_terms_ascii_alias_needs_leading_boundary():
    """2026-12-04:「SiC」(功率)不應命中「ASIC客製化晶片」;HBM4、800VDC 照舊命中"""
    import theme_auto as T
    tmap = {"power_semi": {"name": "功率", "aliases": ["SiC", "GaN"]},
            "asic": {"name": "ASIC 客製晶片", "aliases": ["ASIC"]},
            "memory": {"name": "記憶體", "aliases": ["HBM"]},
            "hvdc": {"name": "HVDC", "aliases": ["800V"]}}
    assert T.match_terms("ASIC客製化晶片", tmap) == ["asic"]
    assert T.match_terms("organic", tmap) == []
    assert T.match_terms("碳化矽SiC", tmap) == ["power_semi"]
    assert T.match_terms("HBM4", tmap) == ["memory"]
    assert T.match_terms("800VDC", tmap) == ["hvdc"]
