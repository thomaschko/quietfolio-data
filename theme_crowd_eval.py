# -*- coding: utf-8 -*-
"""趨勢題材頁「融資擁擠度」既有指標驗證 v2026-11-30-themecrowd —— 依 docs/prereg_theme_crowd_existing.md。
完全照線上算法(theme_page_build.theme_margin_crowd / theme_futures_crowd)重建每個評估日的值,不改公式。
輸出 backtest_out/theme_crowd_eval.json、reports/theme_crowd_eval.md。只描述歷史統計,不構成買賣建議。"""
import bisect
import json
import os
import random
import statistics as st
import sys
from collections import defaultdict

import numpy as np

import crowding_backtest as CB

VERSION = "v2026-11-30-themecrowd"
CFG = {"min_days": 120, "hot": 90, "step": 5, "horizons": (5, 20), "min_n": 3, "block": 4, "boot": 2000, "seed": 20261130,
       "min_pair_dates": 20, "min_hot_obs": 30}


def live_pct(prior_sorted, x):
    """與 theme_page_build 相同:(bisect_left + bisect_right) / 2 / len × 100"""
    return round((bisect.bisect_left(prior_sorted, x) + bisect.bisect_right(prior_sorted, x)) / 2 / len(prior_sorted) * 100, 1)


def median(ps):
    ps = sorted(ps)
    n = len(ps)
    return ps[n // 2] if n % 2 else round((ps[n // 2 - 1] + ps[n // 2]) / 2, 1)


def spearman(x, y):
    if len(x) < 3:
        return None
    rx, ry = np.argsort(np.argsort(x)), np.argsort(np.argsort(y))
    if rx.std() == 0 or ry.std() == 0:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


def run(base=".", out_json="backtest_out/theme_crowd_eval.json", out_md="reports/theme_crowd_eval.md"):
    margin, fut, idx, adj, themes = CB.load(base)
    tw = idx.get("twse") or {}
    dates = sorted({d for m in margin.values() for d in m})
    evals = set(dates[i] for i in range(0, len(dates) - 1 - max(CFG["horizons"]), CFG["step"]))
    want = sorted({c for t in themes.values() for c in t["codes"]})
    pct_m, pct_f, ret = defaultdict(dict), defaultdict(dict), defaultdict(dict)
    for c in want:
        m = margin.get(c) or {}
        ds = [d for d in dates if d in m]
        if not ds:
            continue
        F, _ = CB.factor_series([(a, f) for a, f in (adj.get(c) or [])], ds)
        P = np.array([m[d][1] for d in ds], dtype=float) * F
        prior = []
        for k, d in enumerate(ds):
            lv = m[d][0]
            if d in evals and len(prior) >= CFG["min_days"] and prior[-1] > 0 and not np.isnan(lv):
                pct_m[d][c] = live_pct(prior, lv)
            if d in evals:
                for h in CFG["horizons"]:
                    if k + 1 + h < len(ds):
                        seg = P[k + 1:k + 2 + h]
                        a, b = ds[k + 1], ds[k + 1 + h]
                        if not np.isnan(seg).any() and a in tw and b in tw:
                            ret[(d, h)][c] = float((P[k + 1 + h] / P[k + 1] - 1) * 100 - (tw[b] / tw[a] - 1) * 100)
            if not np.isnan(lv):
                bisect.insort(prior, lv)
        fm = fut.get(c) or {}
        fprior = []
        for d in sorted(fm):
            if d in evals and len(fprior) >= CFG["min_days"]:
                pct_f[d][c] = live_pct(fprior, fm[d])
            bisect.insort(fprior, fm[d])
    obs = []
    for d in sorted(evals):
        for tid, t in themes.items():
            ps = [pct_m[d][c] for c in t["codes"] if c in pct_m[d]]
            if len(ps) < CFG["min_n"]:
                continue
            o = {"date": d, "theme": tid, "med": median(ps)}
            fs = [pct_f[d][c] for c in t["codes"] if c in pct_f[d]]
            o["fmed"] = median(fs) if fs else None
            for h in CFG["horizons"]:
                rs = [ret[(d, h)][c] for c in t["codes"] if c in ret[(d, h)]]
                if len(rs) >= CFG["min_n"]:
                    o[f"ex{h}"] = st.mean(rs)
            obs.append(o)
    rng = random.Random(CFG["seed"])
    bb = lambda s: CB.block_boot(s, {"block": CFG["block"], "boot": CFG["boot"]}, rng)
    by_d = defaultdict(list)
    for o in obs:
        if "ex20" in o:
            by_d[o["date"]].append(o)
    diffs, rhos = [], []
    for d in sorted(by_d):
        hot = [o["ex20"] for o in by_d[d] if o["med"] >= CFG["hot"]]
        cold = [o["ex20"] for o in by_d[d] if o["med"] < CFG["hot"]]
        if hot and cold:
            diffs.append(st.mean(hot) - st.mean(cold))
        r = spearman([o["med"] for o in by_d[d]], [o["ex20"] for o in by_d[d]])
        if r is not None:
            rhos.append(r)
    hot_obs = sum(1 for o in obs if "ex20" in o and o["med"] >= CFG["hot"])
    ci = bb(diffs)
    if len(diffs) < CFG["min_pair_dates"] or hot_obs < CFG["min_hot_obs"]:
        verdict = "樣本不足"
    elif ci and ci[1] < 0:
        verdict = "有證據:擁擠(≥ 90)題材之後 20 日較差"
    elif ci and ci[0] > 0:
        verdict = "有證據:擁擠(≥ 90)題材之後 20 日反而較好(與直覺相反)"
    else:
        verdict = "沒有證據顯示擁擠(≥ 90)題材之後較差或較好"

    def bucket(v):
        return None if v is None else "<50" if v < 50 else "50–90" if v < 90 else "≥90"

    def groups(key, h):
        acc = defaultdict(list)
        for o in obs:
            if f"ex{h}" in o and bucket(o.get(key)):
                acc[bucket(o[key])].append(o[f"ex{h}"])
        return {g: {"n": len(v), "mean": round(st.mean(v), 2), "median": round(st.median(v), 2),
                    "win": round(100 * sum(x > 0 for x in v) / len(v), 1)} for g, v in sorted(acc.items())}
    res = {"version": VERSION, "prereg": "docs/prereg_theme_crowd_existing.md", "period": [dates[0], dates[-1]],
           "themes": len({o["theme"] for o in obs}), "obs": len(obs), "eval_dates": len({o["date"] for o in obs}),
           "main": {"pair_dates": len(diffs), "hot_obs": hot_obs, "mean_diff": round(st.mean(diffs), 2) if diffs else None,
                    "ci": ci, "verdict": verdict},
           "spearman20": {"dates": len(rhos), "mean": round(st.mean(rhos), 3) if rhos else None, "ci": bb(rhos) if rhos else None},
           "margin_groups_20": groups("med", 20), "margin_groups_5": groups("med", 5),
           "futures_groups_20": groups("fmed", 20)}
    os.makedirs(os.path.join(base, os.path.dirname(out_json)), exist_ok=True)
    json.dump(res, open(os.path.join(base, out_json), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.makedirs(os.path.join(base, os.path.dirname(out_md)), exist_ok=True)
    m = res["main"]
    open(os.path.join(base, out_md), "w", encoding="utf-8").write(f"""# 趨勢題材頁融資擁擠度:既有指標驗證 {VERSION}

預先登記:`{res['prereg']}`。只描述歷史統計,不構成買賣建議。

- 期間 {res['period'][0]} – {res['period'][1]};{res['themes']} 個題材、{res['eval_dates']} 個評估日、{res['obs']} 筆題材 × 日
- 成分股用現行清單回推(已知偏誤);題材間成分股重疊,樣本不獨立

## 主要檢定:擁擠(中位數 ≥ 90)− 非擁擠,20 日超額(相對加權指數,百分點)
配對評估日 {m['pair_dates']}、擁擠題材 × 日 {m['hot_obs']};平均差 {m['mean_diff']},95% CI {m['ci']}

**判定:{m['verdict']}**

## 描述
- 每日橫斷面 Spearman(中位數 vs 20 日超額):{json.dumps(res['spearman20'], ensure_ascii=False)}
- 融資中位數三組,20 日:{json.dumps(res['margin_groups_20'], ensure_ascii=False)}
- 融資中位數三組,5 日:{json.dumps(res['margin_groups_5'], ensure_ascii=False)}
- 股期未平倉中位數三組,20 日:{json.dumps(res['futures_groups_20'], ensure_ascii=False)}
""")
    return res


if __name__ == "__main__":
    o = run()
    print(f"[themecrowd] {VERSION} {o['period']} 題材 {o['themes']} 評估日 {o['eval_dates']} → {o['main']} rho {o['spearman20']}")
    sys.exit(0)
