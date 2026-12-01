# -*- coding: utf-8 -*-
"""庫藏股「開始實施」公告的事後表現追蹤 v2026-11-30-bbeval —— 依 docs/prereg_buyback_signals.md(方法先登記,不因結果修改)。
輸出 buyback_eval.json。只描述歷史統計,不構成買賣建議。"""
import csv
import datetime as dt
import glob
import gzip
import json
import os
import random
import re
import statistics as st
import sys
from collections import defaultdict

VERSION = "v2026-11-30-bbeval"
PREREG = "docs/prereg_buyback_signals.md"
CFG = {"horizons": (20, 60), "main_h": 20, "min_n": 30, "min_peers": 5, "dedupe_days": 30, "peer_excl_days": 30,
       "boot": 2000, "seed": 20261130, "group_min_n": 10, "pos_split": 0.5, "drawdown": -20.0, "big_plan_pct": 2.0}
OUT = "buyback_eval.json"


def _load(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def load_prices(base):
    """price_history/YYYYMMDD.json → 交易日曆(有檔案的日期)與 {code: {date: close}}"""
    days, px = [], defaultdict(dict)
    for p in sorted(glob.glob(os.path.join(base, "price_history", "2*.json"))):
        d = os.path.basename(p)[:8]
        if not re.fullmatch(r"\d{8}", d):
            continue
        snap = _load(p, None)
        if not isinstance(snap, dict):
            continue
        days.append(d)
        for c, v in snap.items():
            if re.fullmatch(r"[1-9]\d{3}", c) and v and v[0]:
                px[c][d] = float(v[0])
    return days, px


def load_company(base):
    ind, mkt = {}, {}
    p = os.path.join(base, "af_data", "company.csv.gz")
    if os.path.exists(p):
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                ind[r["code"]] = r.get("industry_code") or None
                mkt[r["code"]] = r.get("market") or None
    return ind, mkt


def events_of(base):
    ev = [e for e in _load(os.path.join(base, "buyback_signals", "events.json"), [])
          if e.get("type") == "resolution" and re.fullmatch(r"[1-9]\d{3}", str(e.get("code", ""))) and e.get("date")]
    ev.sort(key=lambda e: (e["date"], e.get("time") or ""))
    keep, last = [], {}
    for e in ev:
        d = dt.date.fromisoformat(e["date"])
        if e["code"] in last and (d - last[e["code"]]).days <= CFG["dedupe_days"]:
            continue
        last[e["code"]] = d
        keep.append(e)
    return keep


def cluster_boot(pairs, rng):
    """pairs = [(進場日, 值)];以進場日為群集重抽,回 95% CI"""
    by = defaultdict(list)
    for k, v in pairs:
        by[k].append(v)
    keys = list(by)
    if len(keys) < 2:
        return None
    ms = []
    for _ in range(CFG["boot"]):
        xs = [v for k in (rng.choice(keys) for _ in keys) for v in by[k]]
        ms.append(st.mean(xs))
    ms.sort()
    return [round(ms[int(0.025 * len(ms))], 2), round(ms[int(0.975 * len(ms)) - 1], 2)]


def summarize(vals):
    if not vals:
        return {"n": 0}
    return {"n": len(vals), "mean": round(st.mean(vals), 2), "median": round(st.median(vals), 2),
            "win": round(100 * sum(v > 0 for v in vals) / len(vals), 1)}


def run(base=".", now=None):
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    days, px = load_prices(base)
    ind, mkt = load_company(base)
    tx = {d.replace("-", ""): v for d, v in (_load(os.path.join(base, "theme_page", "cache", "_TAIEX.json"), {}).get("px") or []) if v}
    evs = events_of(base)
    # 庫藏股公告日(對照組排除用)
    bb_dates = defaultdict(list)
    for e in evs:
        bb_dates[e["code"]].append(dt.date.fromisoformat(e["date"]))

    rows = []
    for e in evs:
        d8 = e["date"].replace("-", "")
        i0 = next((i for i, d in enumerate(days) if d > d8), None)
        r = {"date": e["date"], "code": e["code"], "name": e.get("name"), "market": e.get("market"),
             "industry": ind.get(e["code"]), "entry_date": days[i0] if i0 is not None else None,
             "m": dict(e.get("metrics_at_seen") or {}, **({"planned_pct_issued": (e.get("parsed") or {})["planned_pct_filed"]}
                                                           if (e.get("parsed") or {}).get("planned_pct_filed") is not None else {})),
             "cross": e.get("cross_at_seen") or [], "frozen_late": e.get("frozen_late")}
        c = e["code"]
        if i0 is not None and c in px and days[i0] in px[c]:
            ent = days[i0]
            r["entry_px"] = px[c][ent]
            for h in CFG["horizons"]:
                if i0 + h >= len(days):
                    continue
                ex = days[i0 + h]
                if ex not in px[c]:
                    continue
                ret = (px[c][ex] / px[c][ent] - 1) * 100
                d_ent = dt.date(int(ent[:4]), int(ent[4:6]), int(ent[6:]))

                def ok_peer(p):
                    if p == c or ent not in px[p] or ex not in px[p]:
                        return False
                    return not any(abs((x - d_ent).days) <= CFG["peer_excl_days"] for x in bb_dates.get(p, []))
                peers = [p for p in px if ind.get(p) and ind.get(p) == ind.get(c) and ok_peer(p)]
                basis = "industry"
                if len(peers) < CFG["min_peers"]:
                    m0 = mkt.get(c) or e.get("market")
                    peers = [p for p in px if mkt.get(p) == m0 and ok_peer(p)]
                    basis = "market"
                if not peers:
                    continue
                peer_ret = st.mean((px[p][ex] / px[p][ent] - 1) * 100 for p in peers)
                r[f"ret{h}"] = round(ret, 2)
                r[f"ex{h}"] = round(ret - peer_ret, 2)
                r[f"basis{h}"] = basis
                r[f"peers{h}"] = len(peers)
                if ent in tx and ex in tx:
                    r[f"vs_taiex{h}"] = round(ret - (tx[ex] / tx[ent] - 1) * 100, 2)
        rows.append(r)

    rng = random.Random(CFG["seed"])
    H = CFG["main_h"]
    done = [r for r in rows if f"ex{H}" in r]
    ci = cluster_boot([(r["entry_date"], r[f"ex{H}"]) for r in done], rng) if done else None
    if len(done) < CFG["min_n"]:
        verdict = "樣本不足"
    elif ci and ci[0] > 0:
        verdict = f"有證據:公告後 {H} 日相對同產業較好"
    elif ci and ci[1] < 0:
        verdict = f"有證據:公告後 {H} 日相對同產業較差"
    else:
        verdict = f"沒有證據顯示公告後 {H} 日相對同產業不同"

    def grp(name, pred):
        a = [r[f"ex{H}"] for r in done if pred(r) is True]
        b = [r[f"ex{H}"] for r in done if pred(r) is False]
        out = {}
        for k, v in (("是", a), ("否", b)):
            s = summarize(v)
            out[k] = s if s["n"] >= CFG["group_min_n"] else {"n": s["n"]}
        return name, out

    def has(key, f):
        return lambda r: None if r["m"].get(key) is None else f(r["m"][key])
    groups = dict([
        grp("收盤在買回區間下半部(≤ 50%)", has("pos_in_range", lambda v: v <= CFG["pos_split"])),
        grp("距近期高點 ≤ −20%", has("from_recent_high_pct", lambda v: v <= CFG["drawdown"])),
        grp("預定買回 ≥ 已發行 2%", has("planned_pct_issued", lambda v: v >= CFG["big_plan_pct"])),
        grp("董監設質偏高(> 30%)", has("pledge_high", bool)),
        grp("公告時在錯殺回檔名單", lambda r: "錯殺回檔" in r["cross"]),
        grp("公告時在多源共振名單", lambda r: "多源共振" in r["cross"]),
    ])
    comp = []
    for e in _load(os.path.join(base, "buyback_signals", "events.json"), []):
        p = e.get("parsed") or {}
        if e.get("type") == "completed" and p.get("bought_shares") is not None and p.get("planned_shares"):
            comp.append(min(1.0, p["bought_shares"] / p["planned_shares"]))
    res = {"version": VERSION, "prereg": PREREG, "generated_at": now.isoformat(timespec="seconds"),
           "tracking_since": min((r["date"] for r in rows), default=None),
           "n_events": len(rows), "pending": len(rows) - len(done),
           "main": {"h": H, "n": len(done), "min_n": CFG["min_n"], "entry_dates": len({r["entry_date"] for r in done}),
                    **({k: v for k, v in summarize([r[f"ex{H}"] for r in done]).items() if k != "n"} if done else {}),
                    "ci": ci, "verdict": verdict,
                    "market_basis": sum(1 for r in done if r.get(f"basis{H}") == "market")},
           "describe": {"ex60": summarize([r["ex60"] for r in rows if "ex60" in r]),
                        "vs_taiex20": summarize([r["vs_taiex20"] for r in rows if "vs_taiex20" in r]),
                        "vs_taiex60": summarize([r["vs_taiex60"] for r in rows if "vs_taiex60" in r]),
                        "groups20": groups,
                        "execution": {"n": len(comp), "mean": round(st.mean(comp) * 100, 1) if comp else None,
                                      "under50_pct": round(100 * sum(x < 0.5 for x in comp) / len(comp), 1) if comp else None}},
           "notes": ["只描述歷史統計,不構成買賣建議",
                     "超額 = 事件股報酬 − 同產業其他股票等權平均(同產業不足 5 檔改用同市場);價格未還原權息",
                     f"有 {H} 日結果的事件滿 {CFG['min_n']} 筆才判定;方法已預先登記,不因結果修改"],
           "rows": rows}
    json.dump(res, open(os.path.join(base, OUT), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return res


if __name__ == "__main__":
    o = run()
    print(f"[bbeval] {VERSION} 事件 {o['n_events']}、待滿 {o['main']['h']} 日 {o['pending']} → {o['main']}")
    sys.exit(0)
