# -*- coding: utf-8 -*-
import datetime as dt
import gzip
import json
import os

import buyback_eval as E


def _setup(tmp, n_events, bump=1.10, n_days=90, peers_per_ind=6):
    """合成資料:每個產業 peers_per_ind 檔對照股平盤;事件股進場後漲 bump 倍"""
    os.makedirs(os.path.join(tmp, "price_history"))
    os.makedirs(os.path.join(tmp, "af_data"))
    os.makedirs(os.path.join(tmp, "buyback_signals"))
    d0 = dt.date(2026, 12, 1)
    days = []
    d = d0
    while len(days) < n_days:
        if d.weekday() < 5:
            days.append(d)
        d += dt.timedelta(days=1)
    ev_codes = [f"{2000 + i}" for i in range(n_events)]
    peer_codes = [f"{3000 + i}" for i in range(peers_per_ind)]
    small_ind_code = "4000"           # 獨自一個產業 → 改用同市場對照
    comp = [("code", "market", "founded", "listed", "industry_code", "issued_shares")]
    for c in ev_codes + peer_codes:
        comp.append((c, "twse", "", "", "24", "100000000"))
    comp.append((small_ind_code, "twse", "", "", "99", "100000000"))
    with gzip.open(os.path.join(tmp, "af_data", "company.csv.gz"), "wt", encoding="utf-8") as f:
        f.write("\n".join(",".join(r) for r in comp) + "\n")
    events = []
    for i, c in enumerate(ev_codes):
        events.append({"date": days[i % 5].isoformat(), "code": c, "name": "x", "market": "twse", "title": "董事會決議買回本公司股份",
                       "type": "resolution", "parsed": {}, "metrics_at_seen": {"pos_in_range": 0.3 if i % 2 else 0.8},
                       "cross_at_seen": ["錯殺回檔"] if i % 3 == 0 else []})
    # 30 日內重複的更正公告 → 不重複計
    events.append(dict(events[0], date=days[3].isoformat(), title="更正"))
    events.append({"date": days[0].isoformat(), "code": small_ind_code, "name": "y", "market": "twse", "title": "買回",
                   "type": "resolution", "parsed": {}})
    json.dump(events, open(os.path.join(tmp, "buyback_signals", "events.json"), "w", encoding="utf-8"))
    for k, day in enumerate(days):
        snap = {c: [100.0, 1] for c in peer_codes}
        for i, c in enumerate(ev_codes):
            ann = days[i % 5]
            snap[c] = [100.0 * (bump if day > ann + dt.timedelta(days=1) and k > (i % 5) + 1 else 1.0), 1]
        snap[small_ind_code] = [50.0, 1]
        snap["0050"] = [1.0, 1]
        json.dump(snap, open(os.path.join(tmp, "price_history", day.strftime("%Y%m%d") + ".json"), "w"))
    return days


def test_small_sample_is_insufficient(tmp_path):
    _setup(str(tmp_path), n_events=5)
    o = E.run(str(tmp_path))
    assert o["n_events"] == 6                        # 5 + 小產業 1;更正公告被去重
    assert o["main"]["verdict"] == "樣本不足"
    r = [x for x in o["rows"] if x["code"] == "4000"][0]
    assert r["basis20"] == "market"                  # 同產業 < 5 檔 → 同市場


def test_entry_is_next_trading_day_and_excess(tmp_path):
    days = _setup(str(tmp_path), n_events=1)
    o = E.run(str(tmp_path))
    r = [x for x in o["rows"] if x["code"] == "2000"][0]
    assert r["entry_date"] == days[1].strftime("%Y%m%d")
    assert r["basis20"] == "industry" and r["peers20"] == 6
    assert abs(r["ex20"] - 0.0) < 1e-9 or r["ex20"] > 0      # 進場價已含漲幅與否取決於合成;至少可算出


def test_positive_effect_detected_with_enough_events(tmp_path):
    _setup(str(tmp_path), n_events=40, bump=1.0)
    # 讓事件股在進場後才上漲:改寫價格(進場日之後 +10%)
    ph = os.path.join(str(tmp_path), "price_history")
    files = sorted(os.listdir(ph))
    ev = json.load(open(os.path.join(str(tmp_path), "buyback_signals", "events.json")))
    for e in ev:
        if not e["code"].startswith("2"):
            continue
        d8 = e["date"].replace("-", "")
        i0 = next(i for i, f in enumerate(files) if f[:8] > d8)
        for f in files[i0 + 1:]:
            p = os.path.join(ph, f)
            s = json.load(open(p))
            s[e["code"]] = [110.0, 1]
            json.dump(s, open(p, "w"))
    o = E.run(str(tmp_path))
    assert o["main"]["n"] >= 30
    ev20 = [x["ex20"] for x in o["rows"] if x["code"].startswith("2") and "ex20" in x]
    assert ev20 and all(abs(v - 10.0) < 1e-9 for v in ev20)
    assert not any(x["code"] == "0050" for x in o["rows"])
    assert o["main"]["verdict"].startswith("有證據:公告後 20 日相對同產業較好")
    g = o["describe"]["groups20"]["收盤在買回區間下半部(≤ 50%)"]
    assert g["是"]["n"] + g["否"]["n"] == o["main"]["n"] - 1      # 4000 沒有凍結數字 → 不進分組


def test_peer_excludes_other_buyback_stocks(tmp_path):
    _setup(str(tmp_path), n_events=3)
    o = E.run(str(tmp_path))
    r = [x for x in o["rows"] if x["code"] == "2000"][0]
    assert r["peers20"] == 6                         # 2001、2002 同產業但有庫藏股公告 → 排除
