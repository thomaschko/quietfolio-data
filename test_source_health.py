# -*- coding: utf-8 -*-
"""2026-12-28 source_health:12/16 MS 改版、12/23 金流雷達上櫃落後、12/24 融資大盤漲跌幅、12/26 券商分點空資料"""
import datetime as dt
import json
import os
import shutil

import source_health as H

HERE = os.path.dirname(os.path.abspath(__file__))
FX = os.path.join(HERE, "fixtures", "source_health")
TPE = H.TPE
CODES = {"2330": "台積電", "3081": "聯亞", "2002": "中鋼"}


def _base(tmp_path, daily="1224", extra=None):
    b = str(tmp_path)
    os.makedirs(os.path.join(b, "theme_page", "cache"), exist_ok=True)
    os.makedirs(os.path.join(b, "config"), exist_ok=True)
    shutil.copy(os.path.join(FX, "_TAIEX.json"), os.path.join(b, "theme_page", "cache", "_TAIEX.json"))
    shutil.copy(os.path.join(HERE, "config", "tw_market_holidays.json"), os.path.join(b, "config"))
    shutil.copy(os.path.join(FX, f"daily_{daily}.json"), os.path.join(b, "daily.json"))
    shutil.copy(os.path.join(FX, "sellside_1216.json"), os.path.join(b, "sellside_insights.json"))
    shutil.copy(os.path.join(FX, "sellside_history_1216.json"), os.path.join(b, "sellside_insights_history.json"))
    for name, obj in (extra or {}).items():
        json.dump(obj, open(os.path.join(b, name), "w", encoding="utf-8"), ensure_ascii=False)
    return b


def _by(o):
    return {x["key"]: x for x in o["items"]}


def test_ms_stale_on_1216_state(tmp_path):
    o = H.run(_base(tmp_path), now=dt.datetime(2026, 12, 16, 21, 0, tzinfo=TPE), code_names=CODES, write_digest=False)
    it = _by(o)
    assert it["sellside_ms"]["status"] == "stale" and it["sellside_ms"]["last_ok"] == "2026-12-11T05:09:40+08:00"
    assert "連續失敗 5 天" in it["sellside_ms"]["detail"]
    assert it["sellside_db"]["status"] == "ok" and it["sellside_hsbc"]["status"] == "ok"
    assert o["summary"]["stale"] >= 1 and any(b["key"] == "sellside_ms" for b in o["summary"]["bad"])


def test_sellside_fail_short_is_warn():
    ss = {"sources": {"ms": {"status": "fail", "items": 0, "last_ok": "x", "errors": ["0 筆:頁面 1 bytes"]}}}
    hist = {"source_state": {"ms": {"fail_dates": ["2026-12-15"]}}}
    assert H.check_sellside(ss, hist)[0]["status"] == "warn"


def test_buyback_and_broker(tmp_path):
    extra = {"buyback_signals.json": {"generated_at": "g", "sources": {
                 "twse": {"ok": True, "attempts": 1, "last_ok": "2026-12-28T18:00:00+08:00"},
                 "tpex": {"ok": False, "err": "Read timed out", "attempts": 3, "stale_from": "2026-12-26T18:00:00+08:00"}}},
             "broker_coverage.json": {"generated_at": "g", "parse_ok": 3702, "parse_fail": 3344,
                                      "coverage": [{"code": "3081"}, {"code": "0907"}]}}
    it = _by(H.run(_base(tmp_path, extra=extra), now=dt.datetime(2026, 12, 28, 10, 0, tzinfo=TPE),
                   code_names=CODES, write_digest=False))
    assert it["buyback_twse"]["status"] == "ok"
    assert it["buyback_tpex"]["status"] == "warn" and it["buyback_tpex"]["last_ok"] == "2026-12-26T18:00:00+08:00"
    assert it["broker_parse"]["status"] == "warn" and "47%" in it["broker_parse"]["detail"]
    assert it["broker_codes"]["status"] == "warn" and "0907" in it["broker_codes"]["detail"]


def test_margin_index_vs_taiex(tmp_path):
    it = _by(H.run(_base(tmp_path, "1224"), now=dt.datetime(2026, 12, 24, 23, 0, tzinfo=TPE), code_names=CODES, write_digest=False))
    m = it["margin_index"]
    assert m["status"] == "warn" and "+2.06%" in m["detail"]          # 12/24 頁面 +0.16%、加權指數 +2.06%
    assert H.index_change_pct(json.load(open(os.path.join(FX, "_TAIEX.json")))["px"], "20261223") == -3.61
    d = json.load(open(os.path.join(FX, "daily_1224.json"), encoding="utf-8"))
    d["marginDrop"]["twseMarketChangePct"] = 2.06
    assert H.check_margin_index(d, json.load(open(os.path.join(FX, "_TAIEX.json"))))[0]["status"] == "ok"


def test_flowradar_dates_1223_warn_1224_ok(tmp_path):
    d23 = json.load(open(os.path.join(FX, "daily_1223.json"), encoding="utf-8"))
    d24 = json.load(open(os.path.join(FX, "daily_1224.json"), encoding="utf-8"))
    w = H.check_flowradar(d23)[0]
    assert w["status"] == "warn" and "上市 20261223、上櫃 20261222" in w["detail"]
    assert H.check_flowradar(d24)[0]["status"] == "ok"


def test_branchflow_empty_1226_is_stale(tmp_path):
    it = _by(H.run(_base(tmp_path, "1226"), now=dt.datetime(2026, 12, 26, 23, 0, tzinfo=TPE), code_names=CODES, write_digest=False))
    assert it["branchflow_empty"]["status"] == "stale" and "universe 0" in it["branchflow_empty"]["detail"]
    d24 = json.load(open(os.path.join(FX, "daily_1224.json"), encoding="utf-8"))
    assert H.check_branchflow(d24)[0]["status"] == "ok"


def test_trading_day_uncertain_marks_radar(tmp_path):
    b = _base(tmp_path, extra={"event_theme_raw.json": {"window": {"recent_start": "2026-12-24"}, "themes": []}})
    o = H.run(b, now=dt.datetime(2026, 12, 29, 17, 0, tzinfo=TPE), code_names=CODES, write_digest=False)
    assert _by(o)["trading_day"]["status"] == "warn"
    raw = json.load(open(os.path.join(b, "event_theme_raw.json"), encoding="utf-8"))
    assert raw["window"]["trading_day_uncertain"] is True and raw["window"]["recent_start"] == "2026-12-24"
    # 有當天檔案 → ok;休市日清單裡的日子 → ok;16:00 前 → skip
    os.makedirs(os.path.join(b, "insti_daily"), exist_ok=True)
    open(os.path.join(b, "insti_daily", "20261229.json"), "w").write("{}")
    assert H.check_trading_day(b, dt.datetime(2026, 12, 29, 17, 0, tzinfo=TPE))[1] is False
    assert H.check_trading_day(b, dt.datetime(2026, 12, 25, 17, 0, tzinfo=TPE))[0][0]["status"] == "ok"
    assert H.check_trading_day(b, dt.datetime(2026, 12, 30, 15, 0, tzinfo=TPE))[0][0]["status"] == "skip"


def test_digest_gets_summary(tmp_path):
    b = _base(tmp_path, "1226", extra={"daily_digest.json": {"date": "20261226"}})
    H.run(b, now=dt.datetime(2026, 12, 26, 23, 0, tzinfo=TPE), code_names=CODES)
    dg = json.load(open(os.path.join(b, "daily_digest.json"), encoding="utf-8"))
    sh = dg["source_health"]
    assert sh["stale"] >= 2 and {x["key"] for x in sh["bad"]} >= {"sellside_ms", "branchflow_empty"}
    assert json.load(open(os.path.join(b, H.OUT), encoding="utf-8"))["version"] == H.VERSION


def test_branchflow_net_only_layout_not_empty():
    """2026-12-29 histock 改版:沒有買賣張,只有淨額 → 不算空資料"""
    bf = {"universe": 700, "branchDate": "2026-12-29", "stockFocus": [{"stock_id": "2330"}],
          "ranking": [{"buy": 0, "sell": 0, "netBuy": -1498000}]}
    assert H.branchflow_empty(bf) is False
    bf["ranking"][0]["netBuy"] = 0
    assert H.branchflow_empty(bf) is True


# ---- 2027-01-02 ----
def test_daily_not_today_is_pending(tmp_path):
    # 18:30 那次:daily.json 還是 12/24 的 → 三項 daily 檢查 + mainforce 都標 pending,不拿舊資料下判斷
    o = H.run(_base(tmp_path, "1224"), now=dt.datetime(2026, 12, 25, 18, 30, tzinfo=TPE), code_names=CODES, write_digest=False)
    it = _by(o)
    for k in ("margin_index", "flowradar_dates", "branchflow_empty", "mainforce_empty"):
        assert it[k]["status"] == "pending" and "待更新" in it[k]["detail"] and "2026-12-24" in it[k]["detail"]
    assert o["daily_json_date"] == "2026-12-24"
    assert all(x["key"] != "margin_index" for x in o["summary"]["bad"])


def test_mainforce_empty_is_stale():
    empty = {"mainForce": {"mainForceDate": "2026-12-31", "universe": 727, "qualified": 0, "topBuy": [], "topSell": []}}
    x = H.check_mainforce(empty)[0]
    assert x["status"] == "stale" and "qualified 0" in x["detail"]
    ok = {"mainForce": {"mainForceDate": "2026-12-30", "qualified": 703, "topBuy": [{}] * 50, "topSell": [{}] * 50}}
    assert H.check_mainforce(ok)[0]["status"] == "ok"
    half = {"mainForce": {"mainForceDate": "2026-12-30", "qualified": 3, "topBuy": [], "topSell": []}}
    assert H.check_mainforce(half)[0]["status"] == "stale"


def test_broker_ratio_only_digit_titles():
    bc = {"generated_at": "g", "parse_ok": 2436, "parse_fail": 4442, "parse_fail_digit": 900,
          "parse_fail_digit_in_table": 300, "parse_fail_digit_year_only": 250, "coverage": []}
    x = H.check_broker(bc, CODES)[0]
    assert x["status"] == "ok" and "900/3336(27%)" in x["detail"] and "全部失敗 4442" in x["detail"]
    bc["parse_fail_digit"] = 2000
    assert H.check_broker(bc, CODES)[0]["status"] == "warn"            # 2000/4436 = 45% > 40%
    old = {"generated_at": "g", "parse_ok": 2436, "parse_fail": 4442, "coverage": []}
    assert "舊版統計" in H.check_broker(old, CODES)[0]["detail"]
