# -*- coding: utf-8 -*-
"""2026-12-28 休市日:config/tw_market_holidays.json 補證交所 API 沒涵蓋的日子(12/25 行憲紀念日)"""
import datetime as dt
import json
import os
import re

import event_theme_radar as R
import trading_calendar as TC

HERE = os.path.dirname(os.path.abspath(__file__))
D = dt.date


def test_config_dates_match_fixed_mmdd():
    cfg = json.load(open(os.path.join(HERE, "config", "tw_market_holidays.json"), encoding="utf-8"))
    assert cfg["fixed_mmdd"] == ["0101", "0228", "0501", "1010", "1225"]      # 與 GAS Freshness.js 一致
    for r in cfg["dates"]:
        assert re.sub(r"\D", "", r["date"])[4:] in cfg["fixed_mmdd"]
    assert "2026-12-25" in [r["date"] for r in cfg["dates"]]


def test_radar_holidays_union_and_api_failure(monkeypatch):
    class Resp:
        def json(self):
            return [{"Date": "1151009", "Name": "國慶日"}, {"Date": "1151231", "Name": "市場無交易,僅辦理結算交割作業"}]
    monkeypatch.setattr(R, "_get_retry", lambda *a, **k: Resp())
    h = R.load_tw_holidays(HERE)
    assert D(2026, 12, 25) in h and D(2026, 10, 9) in h

    def boom(*a, **k):
        raise RuntimeError("network down")
    monkeypatch.setattr(R, "_get_retry", boom)
    h = R.load_tw_holidays(HERE)
    assert h == {D(2026, 12, 25)}                       # API 抓不到,至少用這份檔案
    assert R.is_trading_day(D(2026, 12, 25), h) is False
    assert R.is_trading_day(D(2026, 12, 24), h) is True
    assert R.recent_window_start(D(2026, 12, 25), h, n=3) == D(2026, 12, 22)   # 往前 3 個真正交易日


def test_trading_calendar_reads_config():
    assert TC.is_trading_day("2026-12-25", base=HERE) is False
    assert TC.is_trading_day("2026-12-24", base=HERE) is True
    assert TC.is_trading_day("2026-12-26", base=HERE) is False          # 週六
    assert "20261225" not in TC.known_trading_days(HERE)
    try:
        TC.check_trading_day("20261225", set(), HERE)
        raise AssertionError("12/25 應判為非交易日")
    except ValueError as e:
        assert "休市日" in str(e)
    assert TC.check_trading_day("20261224", {"20261224"}, HERE) == "ok"
