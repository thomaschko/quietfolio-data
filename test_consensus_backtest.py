# -*- coding: utf-8 -*-
"""共識策略回測 v2026-11-30-csbt:出場規則、前視偏差、共識計票、成本、重跑一致、樣本不足、OHLC 解析。"""
import json
import os
import shutil

import consensus_backtest as CB
import ohlc_fetch as OF

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, CB.CFG_FILE), encoding="utf-8"))


def days(n, start=20260901):
    import datetime as dt
    d0 = dt.date(int(str(start)[:4]), int(str(start)[4:6]), int(str(start)[6:]))
    out, d = [], d0
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d += dt.timedelta(days=1)
    return out


def flat_bars(n=60, px=100.0, value=5e7):
    return {d: [px, px * 1.01, px * 0.99, px, 1000, value] for d in days(n)}


def test_manage_stop_target_ma_time():
    m = flat_bars(60)
    D = sorted(m)
    b = CB.Bars(m)
    ei = 30
    # 進場後第 2 天碰到停損
    m2 = dict(m)
    m2[D[31]] = [100, 101, 94, 95, 1000, 5e7]
    b2 = CB.Bars(m2)
    assert CB.manage(b2, ei, 100.0, 95.0, CFG)[2] == "stop"
    # 碰到 2R 停利
    m3 = dict(m)
    m3[D[31]] = [100, 111, 99.5, 110, 1000, 5e7]
    assert CB.manage(CB.Bars(m3), ei, 100.0, 95.0, CFG)[1:] == (110.0, "target")
    # 同一根同時碰到 → 保守算停損
    m4 = dict(m)
    m4[D[31]] = [100, 111, 94, 100, 1000, 5e7]
    assert CB.manage(CB.Bars(m4), ei, 100.0, 95.0, CFG)[2] == "stop"
    # 一直橫盤 → 20 日時間停損
    r = CB.manage(b, ei, 100.0, 90.0, CFG)
    assert r[2] == "time" and r[0] == ei + 19
    # 資料不夠走完 → 不計
    assert CB.manage(b, 50, 100.0, 90.0, CFG) is None


def test_s1_no_lookahead_and_entry_after_signal():
    m = flat_bars(80)
    D = sorted(m)
    sig = D[30]
    # 訊號後第 3 天收紅、回到 MA20 附近
    m[D[33]] = [99.5, 100.5, 99.0, 100.4, 1000, 5e7]
    t = CB.s1(CB.Bars(m), sig, CFG, (0, 0), 5, 1.0)
    assert t and t["entry_date"] == D[34] and t["entry_date"] > sig
    # 進場日之後的資料怎麼改,都不影響觸發與進場
    m2 = dict(m)
    for d in D[35:]:
        m2[d] = [50, 51, 49, 50, 1000, 5e7]
    t2 = CB.s1(CB.Bars(m2), sig, CFG, (0, 0), 5, 1.0)
    assert t2["entry_date"] == t["entry_date"] and t2["entry"] == t["entry"]
    # 訊號日當天收紅不算(最早是下一個交易日的 K 棒)
    m3 = flat_bars(80)
    m3[sig] = [99.5, 100.5, 99.0, 100.4, 1000, 5e7]
    assert CB.s1(CB.Bars(m3), sig, CFG, (0, 0), 5, 1.0) is None


def test_tradeable_filters():
    m = flat_bars(60)
    D = sorted(m)
    m[D[31]] = [109.6, 110, 109, 110, 1000, 5e7]          # 漲停開盤
    b = CB.Bars(m)
    assert not CB.tradeable(b, 31, 30, CFG)
    low = CB.Bars(flat_bars(60, value=1e6))                # 成交值太低
    assert not CB.tradeable(low, 31, 30, CFG)
    assert CB.tradeable(CB.Bars(flat_bars(60)), 31, 30, CFG)


def test_costs_reduce_return():
    c = CB.costs(CFG)
    assert CB.net_ret(100, 100, (0, 0)) == 0
    assert CB.net_ret(100, 100, c) < -0.3                  # 來回至少有證交稅
    assert CB.net_ret(100, 110, c) < 10


def test_consensus_votes():
    e = {"code": "2344", "date": "20261127", "hard": False, "themes": {"NAND"}, "sources": {"wiki", "wiki_preferment"}}
    insti = {"20261127": {"2344": [1, 2, 3, 500]}}
    gh = {"20261127": {"NAND"}}
    c = CB.consensus(e, insti, gh)
    assert c == {"narr": 1, "hard": 0, "fund": 1, "intl": 1, "level": 3}
    # wiki + wiki_preferment 不加票;沒有資金 / 國際資料 → None
    c2 = CB.consensus(dict(e, date="20261001"), insti, gh)
    assert c2["level"] == 1 and c2["fund"] is None and c2["intl"] is None
    # 法人賣超 → 0 票
    assert CB.consensus(e, {"20261127": {"2344": [1, 2, 3, -5]}}, gh)["fund"] == 0


def test_status_uses_excess_vs_b0d():
    ok = {"n": 40, "dates": 31, "vs_b0d_dates": 31}
    assert CB.status_of({"n": 10, "dates": 5, "vs_b0d_dates": 5, "vs_b0d_ci": [1, 2]}, CFG) == "樣本不足"
    assert CB.status_of(dict(ok, vs_b0d_ci=[0.1, 2], ci_pct=[-5, -1]), CFG) == "超額為正"   # 絕對報酬為負也看超額
    assert CB.status_of(dict(ok, vs_b0d_ci=[-2, -0.1]), CFG) == "超額較差"
    assert CB.status_of(dict(ok, vs_b0d_ci=[-1, 1]), CFG) == "未證明"
    assert CB.status_of(dict(ok, vs_b0d_ci=[0.1, 2], vs_b0d_ci_bonf=[-0.5, 3]), CFG, "vs_b0d_ci_bonf") == "未證明"


def test_excess_vs_b0d_pairs_by_signal_date():
    import random
    T = [{"signal": "d1", "ret": 2.0}, {"signal": "d1", "ret": 4.0}, {"signal": "d2", "ret": -1.0}]
    B = [{"signal": "d1", "ret": 1.0}, {"signal": "d2", "ret": -3.0}, {"signal": "d3", "ret": 9.0}]
    o = CB.excess_vs_b0d(T, B, "ret", 200, random.Random(1), (0.05, 0.01))
    assert o["vs_b0d_dates"] == 2 and o["vs_b0d_pct"] == 2.0          # (3−1 + −1+3) / 2


def test_disloc_asof_no_lookahead():
    snaps = [("20261001", {"1111": 30}), ("20261002", {"2222": 40})]   # 10/01 的檔其實 10/02 才產生 → 可得日 10/02
    assert CB.disloc_asof(snaps, "20260930") is None
    assert CB.disloc_asof(snaps, "20261001") == {"1111": 30}
    assert CB.disloc_asof(snaps, "20261002") == {"2222": 40}


def test_load_context_uses_generated_date(tmp_path):
    base = str(tmp_path)
    json.dump({"disloc": {"generated": "2026-10-02", "items": [{"stock_id": "2222", "drawdown": 40}]}},
              open(os.path.join(base, "daily_20261001.json"), "w"))
    _, _, snaps = CB.load_context(base)
    assert CB.disloc_asof(snaps, "20261001") is None                   # 10/01 訊號看不到 10/02 才產生的名單


def test_locked_limit_down_defers_exit():
    m = flat_bars(60)
    D = sorted(m)
    m[D[31]] = [90, 90, 90, 90, 1000, 5e7]                            # 一字跌停
    m[D[32]] = [81, 81, 81, 81, 1000, 5e7]                            # 又一字跌停
    m[D[33]] = [78, 80, 75, 79, 1000, 5e7]
    r = CB.manage(CB.Bars(m), 30, 100.0, 95.0, CFG)
    assert r[0] == 33 and r[1] == 78 and r[2].startswith("locked")


def test_adjusted_bars():
    m = flat_bars(30)
    D = sorted(m)
    adj = [[D[0][:4] + "-" + D[0][4:6] + "-" + D[0][6:], 0.9], [D[20][:4] + "-" + D[20][4:6] + "-" + D[20][6:], 1.0]]
    b = CB.Bars(m, adj)
    assert b.adjusted and abs(b.c[0] - 90) < 1e-9 and b.c[25] == 100
    assert not CB.Bars(m).adjusted


def _mini_base(tmp):
    base = str(tmp)
    shutil.copy(os.path.join(HERE, CB.CFG_FILE), base)
    D = days(90, 20260810)
    os.makedirs(os.path.join(base, "theme_page", "cache"))
    json.dump({"px": [[f"{d[:4]}-{d[4:6]}-{d[6:]}", 30000 + i] for i, d in enumerate(D)]},
              open(os.path.join(base, "theme_page", "cache", "_TAIEX.json"), "w"))
    os.makedirs(os.path.join(base, "ohlc_hist"))
    led = []
    for k, code in enumerate(["1111", "2222", "3333"]):
        m = {}
        for i, d in enumerate(D):
            p = 100 + ((i * (k + 3)) % 7) - 3
            m[d] = [p - 0.5, p + 1, p - 1.5, p + 0.3 * ((-1) ** i), 1000, 5e7]
        json.dump(m, open(os.path.join(base, "ohlc_hist", code + ".json"), "w"))
        for j in range(30, 70, 4):
            led.append({"code": code, "flagged_date": D[j], "detection_type": "keyword_surge", "theme": "NAND、重訊:投資" if k == 0 else "NAND"})
    json.dump(led, open(os.path.join(base, "verification_ledger.json"), "w"), ensure_ascii=False)
    return base


def test_run_deterministic_and_marks_small_samples(tmp_path):
    base = _mini_base(tmp_path)
    o1 = CB.run(base)
    o2 = CB.run(base)
    o1.pop("generated_at"), o2.pop("generated_at")
    assert json.dumps(o1, sort_keys=True) == json.dumps(o2, sort_keys=True)
    assert o1["grid_size"] == 11 and len(o1["results"]) == 33
    assert all(r["status"] == "樣本不足" and r["status_bonf"] == "樣本不足" for r in o1["results"])
    r0 = CB.run(base, s1_rule="r0", out_path="r0.json", only={"S1"})
    assert len(r0["results"]) == 18 and r0["version"].endswith("-S1r0") and all(r["rule"] == "r0" for r in r0["results"])   # 這麼少的資料一律樣本不足
    assert o1["n_tests"] == 33 and "coverage" in o1 and o1["tpex_ok"] is False
    # 成本 0 與實際成本兩版都有
    r = [x for x in o1["results"] if x["strategy"] == "S3" and x["group"] == "ALL"][0]
    if r["cost"]["all"]["n"]:
        assert r["cost0"]["all"]["E_pct"] > r["cost"]["all"]["E_pct"]


def test_digest_summary_and_history(tmp_path):
    import daily_digest as DG
    bt = {"version": "v", "generated_at": "g", "period": ["a", "b"], "grid_size": 11, "notes": ["x"],
          "results": [{"strategy": "S3", "label": "L", "params": {"hold": 5}, "group": "ALL", "status": "樣本不足",
                       "cost": {"oos": {"n": 3, "dates": 2, "E_pct": -1.0}, "all": {"n": 9}}}]}
    s = DG.consensus_bt_summary(bt)
    assert s["rows"][0]["status"] == "樣本不足" and s["rows"][0]["n_all"] == 9 and "status_bonf" in s["rows"][0]
    p = DG.save_consensus_history({"date": "20261130", "A_multi_source_resonance": [{"code": "2344", "sources": ["wiki"], "themes": ["NAND"]}],
                                   "G_cross_confirmed": [{"theme": "NAND", "dual_confirmed": True, "intl_companies": ["AMAT"]}]}, str(tmp_path))
    h = json.load(open(p, encoding="utf-8"))
    assert h["A"][0]["code"] == "2344" and h["G"][0]["dual_confirmed"] is True


# ------------------------------------------------------------------ ohlc_fetch
MI = {"date": "20261127", "tables": [{"fields": ["指數", "收盤指數"], "data": [["x", "1"]]},
                                      {"fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價"],
                                       "data": [["2330", "台積電", "30,000,000", "1", "65,400,000,000", "2,170.00", "2,190.00", "2,160.00", "2,180.00"],
                                                ["2344", "華邦電", "1", "1", "1", "--", "--", "--", "--"],
                                                ["030001", "權證", "1", "1", "1", "1", "1", "1", "1"]]}]}
ST43 = {"aaData": [["115/11/26", "1,234", "56,789", "100.5", "103", "99", "102", "+1.5", "300"]]}


def test_parsers():
    d, rows = OF.parse_mi_index_ohlc(MI)
    assert d == "20261127" and rows == {"2330": [2170.0, 2190.0, 2160.0, 2180.0, 30000000.0, 65400000000.0]}
    assert OF.parse_st43_ohlc(ST43) == {"20261126": [100.5, 103.0, 99.0, 102.0, 1234000.0, 56789000.0]}


def test_fetch_run_twse_then_tpex(tmp_path):
    base = str(tmp_path)
    os.makedirs(os.path.join(base, "theme_page", "cache"))
    json.dump({"px": [["2026-11-26", 1], ["2026-11-27", 1]]}, open(os.path.join(base, "theme_page", "cache", "_TAIEX.json"), "w"))
    json.dump([{"code": "2330"}, {"code": "6488"}], open(os.path.join(base, "verification_ledger.json"), "w"))
    calls = []

    def mi(d):
        calls.append(("mi", d))
        return d, {"2330": [1, 2, 0.5, 1.5, 10, 20]}

    def st(c, ym):
        calls.append(("st", c, ym))
        return {"20261126": [5, 6, 4, 5.5, 1, 2]}
    s = OF.run(base, today="20261127", sleep=lambda x: None, get_mi=mi, get_st43=st)
    assert s["market"] == {"2330": "TWSE", "6488": "TPEx"}
    assert ("st", "2330", "202611") not in calls                         # 上市股不打櫃買
    assert json.load(open(os.path.join(base, "ohlc_hist", "6488.json")))["20261126"][3] == 5.5
    # 重跑:上市日期已抓過就不再抓;當月上櫃會再抓(月份還沒結束)
    calls.clear()
    OF.run(base, today="20261127", sleep=lambda x: None, get_mi=mi, get_st43=st)
    assert not [c for c in calls if c[0] == "mi"] and ("st", "6488", "202611") in calls


def test_parse_tpex_new_site():
    j = {"tables": [{"fields": ["日期", "成交張數", "成交仟元", "開盤", "最高", "最低", "收盤", "漲跌", "筆數"],
                     "data": [["115/11/26", "1,234", "56,789", "100.5", "103", "99", "102", "+1.5", "300"],
                              ["115/11/27", "0", "0", "--", "--", "--", "--", "", "0"]]}]}
    assert OF.parse_tpex_ohlc(j) == {"20261126": [100.5, 103.0, 99.0, 102.0, 1234000.0, 56789000.0]}


def test_s1_requires_close_above_ma20():
    m = flat_bars(80)
    D = sorted(m)
    m[D[33]] = [98.0, 99.5, 97.5, 99.0, 1000, 5e7]        # 收紅但收在 MA20(100)下方 → 不觸發
    assert CB.s1(CB.Bars(m), D[30], CFG, (0, 0), 5, 1.0) is None


def test_parse_tpex_spaced_or_missing_fields():
    row = ["115/11/02", "2,692", "4,998,248", "1,825.00", "1,905.00", "1,805.00", "1,875.00", "-55.00", "13,171"]
    want = {"20261102": [1825.0, 1905.0, 1805.0, 1875.0, 2692000.0, 4998248000.0]}
    assert OF.parse_tpex_ohlc({"tables": [{"fields": ["日 期", "成交張數", "成交仟元", "開盤", "最高", "最低", "收盤", "漲跌", "筆數"], "data": [row]}]}) == want
    assert OF.parse_tpex_ohlc({"tables": [{"title": "個股日成交資訊", "data": [row]}]}) == want     # 沒有欄名 → 用實測欄序


def test_twse_dead_streak_stops_fetch(tmp_path):
    base = str(tmp_path)
    os.makedirs(os.path.join(base, "theme_page", "cache"))
    json.dump({"px": [["2026-11-%02d" % d, 1] for d in range(2, 28)]}, open(os.path.join(base, "theme_page", "cache", "_TAIEX.json"), "w"))
    json.dump([{"code": "2330"}], open(os.path.join(base, "verification_ledger.json"), "w"))
    calls = []

    def mi(d):
        calls.append(d)
        raise RuntimeError("MI_INDEX 失敗: 沒有個股表")
    OF.run(base, today="20261127", sleep=lambda x: None, get_mi=mi, get_st43=lambda c, ym: {})
    assert len(calls) == OF.TWSE_DEAD_STREAK                          # 連續失敗就停,不繼續打
