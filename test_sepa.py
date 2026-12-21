# -*- coding: utf-8 -*-
import datetime as dt
import gzip
import json
import os

import ohlc_full as OF
import sepa_newhigh as SN


def test_parse_twse_tpex_insti():
    j = {"stat": "OK", "tables": [{"fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價"],
                                   "data": [["2330", "台積電", "1,000", "5", "100,000", "100", "102", "99", "101"],
                                            ["0050", "元大台灣50", "1", "1", "1", "1", "1", "1", "1"],
                                            ["1101", "台泥", "0", "0", "0", "--", "--", "--", "--"]]}]}
    assert OF.parse_twse(j) == {"2330": [100.0, 102.0, 99.0, 101.0, 1000.0, 100000.0]}
    assert OF.NAMES["2330"] == "台積電"
    old = {"aaData": [["6488", "環球晶", "500", "+5", "490", "505", "488", "1,234,000", "600,000,000"]]}
    assert OF.parse_tpex(old) == {"6488": [490.0, 505.0, 488.0, 500.0, 1234000.0, 600000000.0]}
    new = {"tables": [{"fields": ["代號", "名稱", "收盤", "漲跌", "開盤", "最高", "最低", "成交股數", "成交金額(元)"],
                       "data": [["8299", "群聯", "800", "-1", "805", "810", "795", "2,000", "1,600,000"]]}]}
    assert OF.parse_tpex(new)["8299"] == [805.0, 810.0, 795.0, 800.0, 2000.0, 1600000.0]
    t86 = {"fields": ["證券代號", "證券名稱", "外陸資買進股數(不含外資自營商)", "外陸資賣出股數(不含外資自營商)",
                      "外陸資買賣超股數(不含外資自營商)", "投信買進股數", "投信賣出股數", "投信買賣超股數",
                      "自營商買賣超股數", "三大法人買賣超股數"],
           "data": [["2330", "台積電", "10", "5", "5,000", "3", "1", "2,000", "-100", "6,900"]]}
    assert OF.parse_insti(t86) == {"2330": [5000.0, 2000.0, -100.0, 6900.0]}


def _days(n, start=dt.date(2025, 1, 2)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d += dt.timedelta(days=1)
    return out


def _series(days, kind):
    """kind: 'leader'(上升趨勢 → 收縮整理 → 帶量突破)、'down'(下降)"""
    rows = []
    for i, d in enumerate(days):
        if kind == "down":
            c = 200 - i * 0.3
            rows.append((d, c, c * 1.01, c * 0.99, c, 1e6, c * 1e6))
            continue
        n = len(days)
        if i < n - 60:
            c = 50 + i * 0.25                                   # 上升
        else:
            j = i - (n - 60)
            top = 50 + (n - 61) * 0.25
            amp = [0.12, 0.07, 0.03][min(2, j // 20)]           # 波動越來越小
            peak = top * (1 - 0.004 * (j // 20))               # 右側高點略低於左側
            c = peak if j % 2 == 0 else peak * (1 - amp)
        vol = 1e6 if i < n - 60 else (1e6 * (0.9 - 0.3 * ((i - (n - 60)) // 20)))
        rows.append((d, c, c * 1.005, c * 0.995, c, max(vol, 2e5), c * max(vol, 2e5)))
    if kind == "down":
        return rows
    # 最後一天帶量突破
    d, o, h, l, c, v, val = rows[-1]
    top = max(r[2] for r in rows[:-1])
    c2 = top * 1.02
    rows[-1] = (d, top, c2 * 1.002, top * 0.999, c2, 4e6, c2 * 4e6)
    return rows


def test_stock_eval_leader_and_down():
    days = _days(320)
    taiex = {d: 20000.0 for d in days}
    e = SN.stock_eval("1111", _series(days, "leader"), taiex, None)
    assert e["stage"] == "第二階段" and e["checks"]["stage2"] and e["new_high_52w"]
    assert e["base"]["in_base"] and e["base"]["contracting"] and e["checks"]["vcp"]
    assert e["checks"]["vol_dry"] and e["checks"]["breakout"]
    assert e["stop_ref"] == [round(e["close"] * 0.95, 2), round(e["close"] * 0.92, 2)]
    d = SN.stock_eval("2222", _series(days, "down"), taiex, None)
    assert d["stage"] == "第四階段" and not d["checks"]["near_high"]


def test_fund_metrics_point_in_time():
    rows = []
    for y, eps in ((2025, [1.0, 1.0, 1.0, 1.0]), (2026, [1.3, 1.5, 1.8, None])):
        for q, e in zip(("03-31", "06-30", "09-30", "12-31"), eps):
            if e is None:
                continue
            lag = SN.CFG["report_lag_days"][q]
            avail = (dt.date.fromisoformat(f"{y}-{q}") + dt.timedelta(days=lag)).strftime("%Y%m%d")
            rows.append((avail, f"{y}-{q}", e, 100.0 * e, 40.0 * e))
    f = SN.fund_metrics(rows, "20261120")
    assert f["q"] == "2026-09-30" and f["eps_yoy"] == 80.0 and f["eps_accel"]
    f = SN.fund_metrics(rows, "20261010")                          # 第 3 季還沒公告
    assert f["q"] == "2026-06-30" and f["eps_yoy"] == 50.0


def test_store_load_and_run_end_to_end(tmp_path):
    base = str(tmp_path)
    days = _days(320)
    os.makedirs(os.path.join(base, "theme_page", "cache"))
    json.dump({"px": [[f"{d[:4]}-{d[4:6]}-{d[6:]}", 20000.0 + i] for i, d in enumerate(days)]},
              open(os.path.join(base, "theme_page", "cache", "_TAIEX.json"), "w"))
    lead, down = _series(days, "leader"), _series(days, "down")
    by = {r[0]: r for r in lead}
    bd = {r[0]: r for r in down}
    tw = lambda d: {"1111": list(by[d][1:])} if d in by else OF.HOLIDAY      # 合成資料以外的平日當休市
    tp = lambda d: {"2222": list(bd[d][1:])}
    fi = lambda d: ({"1111": [1000.0, 500.0, 0.0, 1500.0]}, {})
    last = dt.datetime.strptime(days[-1], "%Y%m%d")
    now = dt.datetime(last.year, last.month, last.day, 18, tzinfo=dt.timezone(dt.timedelta(hours=8)))
    r = OF.run(base, now=now, sleep=lambda s: None, ftw=tw, ftp=tp, fin=fi, max_days=400)
    assert r["done"] == 320
    got = OF.load_ohlc(base)
    assert len(got["1111"]["rows"]) == 320 and got["2222"]["mkt"] == "TPEx"
    res = SN.run(base, now=now)
    assert res["asof"] == days[-1] and res["universe"] == 2
    codes = [s["code"] for s in res["stocks"]]
    assert codes == ["1111"] and res["stocks"][0]["checks"]["breakout"]
    assert res["stocks"][0]["insti_5d_yi"] is not None
    assert res["counts"]["new_high_52w"] == 1


def test_backtest_simulate_rules():
    import sepa_backtest as BT
    rows = [("d0", 100, 101, 99, 100, 1, 1)] + [("d%d" % i, 100, 101, 99, 100, 1, 1) for i in range(1, 5)]
    sma = [None] * len(rows)
    # 第 2 天盤中跌破 −7% → 停損 93,扣成本
    r = rows[:]
    r[2] = ("d2", 98, 98, 90, 91, 1, 1)
    ret, hold = BT.simulate(r, 1, sma)
    assert round(ret, 3) == round(-7 - 0.585, 3) and hold == 2
    # 跳空低開在停損之下 → 以開盤價
    r = rows[:]
    r[2] = ("d2", 90, 91, 89, 90, 1, 1)
    assert round(BT.simulate(r, 1, sma)[0], 3) == round(-10 - 0.585, 3)
    # 先漲過 +2R(+14%)→ 停損移到進場價,之後回落 → 0 − 成本
    r = rows[:]
    r[2] = ("d2", 101, 115, 100.5, 114, 1, 1)
    r[3] = ("d3", 110, 111, 99, 100, 1, 1)
    assert round(BT.simulate(r, 1, sma)[0], 3) == round(-0.585, 3)
    # 分段停損:−4% 出一半、−8% 出一半
    r = rows[:]
    r[2] = ("d2", 99, 99, 95.5, 96, 1, 1)
    r[3] = ("d3", 95, 95, 91, 92, 1, 1)
    assert round(BT.simulate(r, 1, sma, [[4.0, 0.5], [8.0, 0.5]])[0], 3) == round(-6 - 0.585, 3)


def test_backtest_insufficient_data(tmp_path):
    import sepa_backtest as BT
    r = BT.run(str(tmp_path))
    assert r["status"] == "資料不足"


def test_tpex_insti_csv_and_fmt():
    row = ["6488", "環球晶"] + ["0"] * 2 + ["1,000"] + ["0"] * 8 + ["-200"] + ["0"] * 8 + ["50", "850"]
    txt = "\n".join([",".join('"%s"' % x for x in ["代號", "名稱"] + ["x"] * 22), ",".join('"%s"' % x for x in row)])
    assert OF.parse_tpex_insti_csv(txt) == {"6488": [1000.0, -200.0, 50.0, 850.0]}
    assert OF._fmt(31795123.0) == "31795123" and OF._fmt(23.35) == "23.35" and OF._fmt(1234.56789) == "1234.5679"


def test_audit_f5_limit_locks():
    import sepa_backtest as BT
    base = [("d0", 100, 101, 99, 100, 1, 1)]
    sma = [None] * 6
    # 進場日一字漲停 → 買不到
    rows = base + [("d1", 110, 110, 110, 110, 1, 1)] + [("d%d" % i, 110, 111, 109, 110, 1, 1) for i in range(2, 6)]
    assert BT.simulate(rows, 1, sma) == (None, BT.UNFILLED)
    # 停損日一字跌停 → 順延到下一天開盤
    rows = base + [("d1", 100, 101, 99, 100, 1, 1), ("d2", 90, 90, 90, 90, 1, 1), ("d3", 88, 92, 87, 91, 1, 1),
                   ("d4", 91, 92, 90, 91, 1, 1), ("d5", 91, 92, 90, 91, 1, 1)]
    ret, hold = BT.simulate(rows, 1, sma)
    assert round(ret, 3) == round(-12 - 0.585, 3) and hold == 3


def test_audit_f1_drawdown_order_independent():
    import random
    import sepa_backtest as BT
    rets = [5, -3, -4, 8, -2, -6, 3]
    a = BT.describe(rets)["max_drawdown_pp"]
    assert a == -8.0                                           # 累積 5,2,-2,6,4,-2,1 → 高點 6 到 -2
    # 依日期排序後才算:亂序輸入 + 排序 = 同一個結果
    sig = [{"date": "2026%04d" % i, "code": "1", "ret": r} for i, r in enumerate(rets)]
    random.Random(1).shuffle(sig)
    sig.sort(key=lambda s: (s["date"], s["code"]))
    assert BT.describe([s["ret"] for s in sig])["max_drawdown_pp"] == a


def test_audit_f2_ipo_by_listing_and_window():
    days = _days(120)
    rows = _series(days, "leader")
    e = SN.stock_eval("1111", rows, {d: 1.0 for d in days}, None, listed="20200101")
    assert e["ipo"] is False and e["hi_window_days"] == 120
    e = SN.stock_eval("1111", rows, {d: 1.0 for d in days}, None, listed=days[0])
    assert e["ipo"] is True


def test_audit_f4_parse_taiex():
    j = {"tables": [{"fields": ["指數", "收盤指數", "漲跌(+/-)", "漲跌點數", "漲跌百分比(%)"],
                     "data": [["寶島股價指數", "40,000.1", "+", "1", "0"], ["發行量加權股價指數", "38,437.38", "+", "1", "0"]]}]}
    assert OF.parse_taiex(j) == 38437.38


def test_adj_check_beyond_limit_and_halt():
    import sepa_newhigh as SN
    days = ["20260601", "20260602", "20260603", "20260604", "20260605", "20260608"]
    mk = lambda cl: [(d, c, c, c, c, 1000, 1e8) for d, c in zip(days, cl)]
    data = {
        "1111": {"mkt": "twse", "rows": mk([100, 90.5, 82, 82, 82, 82])},            # 連兩根跌停:真的跌停,不算超限
        "2222": {"mkt": "twse", "rows": mk([100, 100, 100, 85, 85, 85])},             # 沒係數、−15% → 超限
        "3333": {"mkt": "twse", "rows": mk([100, 100, 100, 85, 85, 85])},             # 有係數 0.85 → 還原後沒跳
        "4444": {"mkt": "tpex", "rows": [r for r in mk([50, 50, 50, 50, 50, 80]) if r[0] not in ("20260603", "20260604", "20260605")]},
    }
    adj = {"3333": [("20260601", 0.85), ("20260604", 1.0)], "4444": [("20260601", 1.0)]}
    r = SN._adj_check(data, adj, "20260608", {"2222": "乙"}, {}, {"3333": "2026-06-01"})
    got = {x[0]: x for x in r["beyond_limit"]}
    assert set(got) == {"2222", "4444"}
    assert got["2222"][1:5] == ["乙", "20260604", -15.0, False] and got["2222"][5] == 0
    assert got["4444"][5] == 3 and got["4444"][4] is True                            # 停牌 3 天後 +60%(減資恢復交易型)
    assert r["limit_down_only"] == 1 and r["no_factor"] == 2 and r["kept"] == 1

