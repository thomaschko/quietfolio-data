# -*- coding: utf-8 -*-
"""槓桿擁擠度回測 v2026-11-30-crowding:分位、狀態分類、缺資料不插補。"""
import math

import numpy as np

import crowding_backtest as CB


def test_own_pct_and_min_history():
    a = np.arange(200, dtype=float)
    assert CB.own_pct(a, 199, 252, 120) == 100.0
    assert CB.own_pct(a, 50, 252, 120) is None            # 歷史 < 120 → 改用橫斷面
    b = np.array([np.nan] * 10 + list(range(150)), dtype=float)
    assert CB.own_pct(b, 159, 252, 120) == 100.0          # NaN 不計入


def _rec(**kw):
    r = {"cs20": 0.0, "lv": 1000.0, "cs20f": None, "p_cs": 50.0, "p_lv": 50.0, "p_fcs": None, "gP20": 0.0, "gL20": 0.0}
    r.update(kw)
    return r


def test_states_follow_prereg_order():
    hot = _rec(p_cs=100, p_lv=100, gP20=0.05)                          # crowd 100、價漲 → 🔥
    against = _rec(gP20=math.log(0.9), gL20=math.log(1.2))
    healthy = _rec(p_cs=10, p_lv=10, gP20=math.log(1.15), cs20=-0.05)
    delever = _rec(gP20=-0.02, gL20=math.log(0.8))
    rs = CB.score_day([hot, against, healthy, delever, _rec()])
    assert [r["state"] for r in rs] == ["hot", "against", "healthy", "delever", "neutral"]
    assert rs[0]["components"] == ["margin"]                            # 沒有股期 → 只用融資(權重重新正規化)
    assert abs(rs[0]["crowd"] - 100) < 1e-9


def test_theme_crowd_live_pct_matches_page():
    import theme_crowd_eval as TE
    assert TE.live_pct([1.0, 2.0, 3.0, 4.0], 4.0) == 87.5      # 與 theme_page_build.pct 同一公式
    assert TE.median([10, 90, 95]) == 90 and TE.median([10, 20, 90, 100]) == 55.0


def test_theme_page_crowd_validation_passthrough(tmp_path):
    import json
    import os
    import theme_page_build as T
    assert T.crowd_validation(str(tmp_path)) == "not_built"
    os.makedirs(tmp_path / "backtest_out")
    json.dump({"version": "v", "period": ["a", "b"], "prereg": "p",
               "main": {"verdict": "沒有證據", "hot_obs": 51, "pair_dates": 42, "mean_diff": -3.74, "ci": [-7.78, 1.49]}},
              open(tmp_path / "backtest_out" / "theme_crowd_eval.json", "w"))
    v = T.crowd_validation(str(tmp_path))
    assert v["verdict"] == "沒有證據" and v["ci"] == [-7.78, 1.49] and v["hot_obs"] == 51
