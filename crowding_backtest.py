# -*- coding: utf-8 -*-
"""槓桿擁擠度(CrowdScore)回測 v2026-11-30-crowding —— 依 docs/prereg_leverage_crowding.md(2026-11-30 登記)。

只用 repo 既有資料:margin_hist/(融資張數 + 收盤)、stock_futures/oi.csv.gz(股期未平倉)、adj_factors.json、
margin_hist/index.csv(加權 / 櫃買指數)、theme_page/*.json(題材成分股,現行清單回推 = 已知偏誤)。
輸出 backtest_out/crowding_bt.json 與 reports/crowding_backtest.md。只描述歷史統計,不構成買賣建議。
"""
import csv
import glob
import gzip
import io
import json
import math
import os
import random
import statistics as st
import sys
from collections import defaultdict

import numpy as np

VERSION = "v2026-11-30-crowding"
CFG = {
    "W": 20, "W5": 5, "own_window": 252, "min_own": 120,
    "margin_base_lots": 300, "fut_base_shares": 100000,
    "w_margin": 0.45, "w_fut": 0.30, "margin_mix": (0.6, 0.4),
    "hot": 80, "healthy_max": 50,
    "eval_step": 5, "horizons": (5, 20), "block": 4, "boot": 2000, "seed": 20261130,
    "min_pair_dates": 30, "min_group_n": 100,
}
LN = math.log
TH = {"p_pos": 0.0, "p_neg5": LN(0.95), "lev_up10": LN(1.10), "p_up10": LN(1.10), "lev_dn15": LN(0.85)}
STATES = ["hot", "against", "healthy", "delever", "neutral"]
STATE_ZH = {"hot": "🔥 擁擠追價", "against": "⚠️ 逆勢加槓桿", "healthy": "✅ 健康上攻", "delever": "🧊 去槓桿完成中", "neutral": "⚪ 中性"}


def _rows(p):
    with gzip.open(p, "rt", encoding="utf-8") as f:
        yield from csv.DictReader(f)


def load(base="."):
    margin = defaultdict(dict)   # code -> {date: (lots, close, market)}
    for p in sorted(glob.glob(os.path.join(base, "margin_hist", "20*.csv.gz"))):
        for r in _rows(p):
            c = r["code"]
            if len(c) != 4 or not c.isdigit():
                continue
            try:
                lots = float(r["margin_lots"] or "nan")
                close = float(r["close"] or "nan")
            except ValueError:
                continue
            margin[c][r["date"]] = (lots, close, r["market"])
    fut = defaultdict(dict)
    p = os.path.join(base, "stock_futures", "oi.csv.gz")
    if os.path.exists(p):
        for r in _rows(p):
            fut[r["code"]][r["date"]] = float(r["oi_shares"] or 0)
    idx = defaultdict(dict)
    with open(os.path.join(base, "margin_hist", "index.csv"), encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                idx[r["market"]][r["date"]] = float(r["close"])
            except ValueError:
                pass
    adj = (json.load(open(os.path.join(base, "adj_factors.json"), encoding="utf-8")).get("stocks") or {}) \
        if os.path.exists(os.path.join(base, "adj_factors.json")) else {}
    themes = {}
    for p in glob.glob(os.path.join(base, "theme_page", "*.json")):
        try:
            o = json.load(open(p, encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(o, dict) and isinstance(o.get("stocks"), list) and isinstance(o.get("theme"), dict):
            themes[o["theme"]["id"]] = {"name": o["theme"].get("name"), "codes": [s["code"] for s in o["stocks"] if s.get("code")],
                                        "terms": o["theme"].get("radar_terms") or []}
    return margin, fut, idx, adj, themes


def factor_series(segs, dates):
    if not segs:
        return np.ones(len(dates)), False
    segs = sorted((a, f) for a, f in segs)
    out, j, cur = [], 0, segs[0][1]
    for d in dates:
        while j < len(segs) and segs[j][0] <= d:
            cur = segs[j][1]
            j += 1
        out.append(cur)
    return np.array(out, dtype=float), True


def own_pct(arr, i, win, min_own):
    """arr[i] 在 arr[max(0,i-win+1):i+1] 的分位(0–100,同值取一半);有效值 < min_own → None"""
    w = arr[max(0, i - win + 1):i + 1]
    w = w[~np.isnan(w)]
    v = arr[i]
    if np.isnan(v) or len(w) < min_own:
        return None
    return float(((w < v).sum() + 0.5 * ((w == v).sum() - 1)) / max(1, len(w) - 1) * 100)


def compute(margin, fut, idx, adj, cfg=CFG):
    """→ 每個交易日每檔的 dict(只在評估日);加上前瞻報酬。"""
    all_dates = sorted({d for m in margin.values() for d in m})
    di = {d: i for i, d in enumerate(all_dates)}
    W = cfg["W"]
    evals = list(range(W + 1, len(all_dates) - 1 - max(cfg["horizons"]), cfg["eval_step"]))
    rows = defaultdict(list)       # eval date -> [rec]
    n_adj = 0
    for c, m in margin.items():
        ds = [d for d in all_dates if d in m]
        if len(ds) < W + 30:
            continue
        pos = np.array([di[d] for d in ds])
        L = np.array([m[d][0] for d in ds], dtype=float)
        Praw = np.array([m[d][1] for d in ds], dtype=float)
        mk = m[ds[-1]][2]
        F, has = factor_series([(a.replace("-", "")[:4] + "-" + a.replace("-", "")[4:6] + "-" + a.replace("-", "")[6:], f)
                                for a, f in (adj.get(c) or [])], ds)
        n_adj += has
        P = Praw * F
        # 交易日缺漏時以「該股自己的第 k 筆」當窗口(停牌日不算)
        with np.errstate(divide="ignore", invalid="ignore"):
            gP = np.full(len(ds), np.nan)
            gL = np.full(len(ds), np.nan)
            gP5 = np.full(len(ds), np.nan)
            gL5 = np.full(len(ds), np.nan)
            gP[W:] = np.log(P[W:] / P[:-W])
            gL[W:] = np.log((L[W:] + 1) / (L[:-W] + 1))
            gP5[5:] = np.log(P[5:] / P[:-5])
            gL5[5:] = np.log((L[5:] + 1) / (L[:-5] + 1))
            base_ok = np.zeros(len(ds), dtype=bool)
            base_ok[W:] = L[:-W] >= cfg["margin_base_lots"]
            exr = np.zeros(len(ds), dtype=bool)
            exr[W:] = F[W:] != F[:-W]
            CS = np.where(base_ok & ~exr, gL - gP, np.nan)
            CS5 = gL5 - gP5
        fm = fut.get(c) or {}
        if fm:
            O = np.array([fm.get(d, np.nan) for d in ds], dtype=float)
            gO = np.full(len(ds), np.nan)
            with np.errstate(divide="ignore", invalid="ignore"):
                gO[W:] = np.log((O[W:] + 1) / (O[:-W] + 1))
                fbase = np.zeros(len(ds), dtype=bool)
                fbase[W:] = O[:-W] >= cfg["fut_base_shares"]
            CSf = np.where(fbase & ~exr, gO - gP, np.nan)
        else:
            CSf = None
        Lm = np.where(L > 0, L, np.nan)
        pos_of = {p: k for k, p in enumerate(pos)}
        ix = idx.get(mk) or {}
        for ei in evals:
            k = pos_of.get(ei)
            if k is None or k < W or np.isnan(CS[k]) or np.isnan(gP[k]):
                continue
            rec = {"code": c, "mkt": mk, "gP20": float(gP[k]), "gL20": float(gL[k]), "cs20": float(CS[k]),
                   "accel": float(CS5[k] - CS[k] / 4) if not np.isnan(CS5[k]) else None,
                   "p_cs": own_pct(CS, k, cfg["own_window"], cfg["min_own"]),
                   "p_lv": own_pct(Lm, k, cfg["own_window"], cfg["min_own"]),
                   "p_fcs": own_pct(CSf, k, cfg["own_window"], cfg["min_own"]) if CSf is not None and not np.isnan(CSf[k]) else None,
                   "cs20f": float(CSf[k]) if CSf is not None and not np.isnan(CSf[k]) else None,
                   "lv": float(L[k])}
            # 前瞻:t+1 收盤進場,t+1+h 收盤出場(該股自己的下一筆)
            for h in cfg["horizons"]:
                if k + 1 + h < len(ds) and ds[k + 1] in ix and ds[k + 1 + h] in ix:
                    seg = P[k + 1:k + 2 + h]
                    if np.isnan(seg).any():      # 期間缺收盤 → 跳過,不插補
                        continue
                    r = (P[k + 1 + h] / P[k + 1] - 1) * 100
                    rec[f"ex{h}"] = float(r - (ix[ds[k + 1 + h]] / ix[ds[k + 1]] - 1) * 100)
                    rec[f"dd{h}"] = float((np.min(seg) / P[k + 1] - 1) * 100)
            rows[all_dates[ei]].append(rec)
    return rows, all_dates, n_adj


def cross_pct(vals):
    """橫斷面分位(短歷史用)"""
    s = sorted(v for v in vals if v is not None)
    n = len(s)
    import bisect

    def f(v):
        if v is None or n < 2:
            return None
        lo, hi = bisect.bisect_left(s, v), bisect.bisect_right(s, v)
        return (lo + 0.5 * (hi - lo - 1)) / (n - 1) * 100
    return f


def score_day(recs, cfg=CFG):
    fcs, flv, ffc = cross_pct([r["cs20"] for r in recs]), cross_pct([r["lv"] for r in recs]), cross_pct([r["cs20f"] for r in recs])
    for r in recs:
        short = r["p_cs"] is None or r["p_lv"] is None
        pcs = r["p_cs"] if r["p_cs"] is not None else fcs(r["cs20"])
        plv = r["p_lv"] if r["p_lv"] is not None else flv(r["lv"])
        a, b = cfg["margin_mix"]
        comp = {"margin": a * pcs + b * plv}
        if r["cs20f"] is not None:
            pf = r["p_fcs"] if r["p_fcs"] is not None else ffc(r["cs20f"])
            if pf is not None:
                comp["futures"] = pf
        w = {"margin": cfg["w_margin"], "futures": cfg["w_fut"]}
        tot = sum(w[k] for k in comp)
        r["crowd"] = sum(comp[k] * w[k] for k in comp) / tot
        r["components"] = sorted(comp)
        r["short_history"] = short
        gP, gL, cs = r["gP20"], r["gL20"], r["cs20"]
        if r["crowd"] >= cfg["hot"] and gP > TH["p_pos"]:
            r["state"] = "hot"
        elif gP < TH["p_neg5"] and gL > TH["lev_up10"]:
            r["state"] = "against"
        elif gP > TH["p_up10"] and cs < 0 and r["crowd"] < cfg["healthy_max"]:
            r["state"] = "healthy"
        elif gP < 0 and gL < TH["lev_dn15"]:
            r["state"] = "delever"
        else:
            r["state"] = "neutral"
    # 每日橫斷面五分位
    srt = sorted(recs, key=lambda x: x["crowd"])
    for i, r in enumerate(srt):
        r["q"] = min(4, i * 5 // max(1, len(srt)))
    return recs


def block_boot(series, cfg, rng):
    """series:依評估日排序的值(每日一個);移動區塊 bootstrap 平均的 95% CI"""
    n, b = len(series), cfg["block"]
    if n < 2:
        return None
    ms = []
    for _ in range(cfg["boot"]):
        s = []
        while len(s) < n:
            j = rng.randrange(max(1, n - b + 1))
            s.extend(series[j:j + b])
        ms.append(st.mean(s[:n]))
    ms.sort()
    return [round(ms[int(0.025 * len(ms))], 2), round(ms[int(0.975 * len(ms)) - 1], 2)]


def group_stats(by_date, key_fn, h, cfg, rng):
    """by_date: [(date, [recs])];key_fn(rec) → 群組名。回傳每群:n、日數、平均、中位、勝率、平均最大回撤、日平均 CI"""
    acc = defaultdict(list)
    daily = defaultdict(list)
    for d, recs in by_date:
        g_day = defaultdict(list)
        for r in recs:
            if f"ex{h}" not in r:
                continue
            g = key_fn(r)
            acc[g].append(r)
            g_day[g].append(r[f"ex{h}"])
        for g, v in g_day.items():
            daily[g].append((d, st.mean(v)))
    out = {}
    for g, rs in acc.items():
        ex = [r[f"ex{h}"] for r in rs]
        series = [v for _, v in sorted(daily[g])]
        out[str(g)] = {"n": len(rs), "dates": len(series), "mean": round(st.mean(ex), 2), "median": round(st.median(ex), 2),
                       "win": round(100 * sum(x > 0 for x in ex) / len(ex), 1),
                       "avg_dd": round(st.mean(r[f"dd{h}"] for r in rs), 2),
                       "date_mean": round(st.mean(series), 2), "ci": block_boot(series, cfg, rng)}
    return out, daily


def main_test(daily20, cfg, rng):
    hot, hl = dict(daily20.get("hot", [])), dict(daily20.get("healthy", []))
    ds = sorted(set(hot) & set(hl))
    diffs = [hot[d] - hl[d] for d in ds]
    res = {"pair_dates": len(ds), "mean_diff": round(st.mean(diffs), 2) if diffs else None, "ci": block_boot(diffs, cfg, rng)}
    return res


def run(base=".", out_json="backtest_out/crowding_bt.json", out_md="reports/crowding_backtest.md"):
    cfg = CFG
    rng = random.Random(cfg["seed"])
    margin, fut, idx, adj, themes = load(base)
    rows, all_dates, n_adj = compute(margin, fut, idx, adj, cfg)
    by_date = [(d, score_day(rows[d], cfg)) for d in sorted(rows)]
    res = {"version": VERSION, "prereg": "docs/prereg_leverage_crowding.md", "period": [all_dates[0], all_dates[-1]],
           "eval_dates": len(by_date), "stocks_scored": len({r["code"] for _, rs in by_date for r in rs}),
           "stocks_adjusted": n_adj, "records": sum(len(rs) for _, rs in by_date),
           "short_history_share": round(st.mean(r["short_history"] for _, rs in by_date for r in rs), 3),
           "with_futures_share": round(st.mean("futures" in r["components"] for _, rs in by_date for r in rs), 3)}
    daily_by_h = {}
    for h in cfg["horizons"]:
        s_state, daily = group_stats(by_date, lambda r: r["state"], h, cfg, rng)
        s_q, _ = group_stats(by_date, lambda r: r["q"] + 1, h, cfg, rng)
        res[f"state_{h}"] = s_state
        res[f"quintile_{h}"] = s_q
        daily_by_h[h] = daily
    mt = main_test(daily_by_h[20], cfg, rng)
    n_hot = res["state_20"].get("hot", {}).get("n", 0)
    n_hl = res["state_20"].get("healthy", {}).get("n", 0)
    if mt["pair_dates"] < cfg["min_pair_dates"] or n_hot < cfg["min_group_n"] or n_hl < cfg["min_group_n"]:
        verdict = "樣本不足(不通過)"
    elif mt["ci"] and mt["ci"][1] < 0:
        verdict = "通過:🔥 擁擠追價的 20 日超額顯著低於 ✅ 健康上攻"
    else:
        verdict = "不通過:🔥 與 ✅ 的差異不顯著(或方向相反),依規格不上線,權重與門檻需另開新版本重訂"
    mt["verdict"] = verdict
    res["main_test"] = mt
    # 題材層(等權)
    th_rows = []
    for d, recs in by_date:
        byc = {r["code"]: r for r in recs}
        for tid, t in themes.items():
            rs = [byc[c] for c in t["codes"] if c in byc and "ex20" in byc[c]]
            if len(rs) < 3:
                continue
            th_rows.append({"date": d, "theme": tid, "crowd": st.mean(r["crowd"] for r in rs),
                            "breadth": st.mean(r["state"] == "hot" for r in rs), "ex20": st.mean(r["ex20"] for r in rs),
                            "dd20": st.mean(r["dd20"] for r in rs)})
    tq = defaultdict(list)
    for d in sorted({x["date"] for x in th_rows}):
        day = sorted([x for x in th_rows if x["date"] == d], key=lambda x: x["crowd"])
        for i, x in enumerate(day):
            x["q"] = min(4, i * 5 // len(day)) + 1
    for x in th_rows:
        tq[x["q"]].append(x)
    res["theme_quintile_20"] = {str(q): {"n": len(v), "mean": round(st.mean(x["ex20"] for x in v), 2),
                                         "win": round(100 * sum(x["ex20"] > 0 for x in v) / len(v), 1)} for q, v in sorted(tq.items())}
    res["themes_used"] = len({x["theme"] for x in th_rows})
    res["cross_matrix"] = "未驗證:發酵雷達只有 2026-09-22 之後的紀錄,且驗證台帳沒有記錄發酵階段;九格無法回測,只能從現在起累積"
    os.makedirs(os.path.dirname(out_json), exist_ok=True)
    json.dump(res, open(os.path.join(base, out_json), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.makedirs(os.path.join(base, os.path.dirname(out_md)), exist_ok=True)
    open(os.path.join(base, out_md), "w", encoding="utf-8").write(report_md(res))
    return res


def _tbl(d, order, label):
    lines = ["| 組 | n | 評估日 | 平均超額 | 中位 | 勝率 | 平均最大回撤 | 日平均(95% CI) |", "|---|---|---|---|---|---|---|---|"]
    for k in order:
        s = d.get(str(k))
        if not s:
            continue
        lines.append(f"| {label(k)} | {s['n']} | {s['dates']} | {s['mean']} | {s['median']} | {s['win']}% | {s['avg_dd']} | {s['date_mean']} ({s['ci']}) |")
    return "\n".join(lines)


def report_md(r):
    mt = r["main_test"]
    return f"""# 槓桿擁擠度回測 {r['version']}

預先登記:`{r['prereg']}`(2026-11-30,看結果前寫定)。只描述歷史統計,不構成買賣建議。

- 期間 {r['period'][0]} – {r['period'][1]},評估日 {r['eval_dates']} 個(每 5 個交易日),{r['stocks_scored']} 檔、{r['records']} 筆
- 用還原價的股票 {r['stocks_adjusted']} 檔;短歷史(改用橫斷面分位)比例 {r['short_history_share']};有股期元件比例 {r['with_futures_share']}
- 權證元件未納入;處置 / 停資無歷史資料、未排除;題材成分股用現行清單回推(已知偏誤)

## 主要檢定(上線判準)
🔥 擁擠追價 − ✅ 健康上攻,20 日超額(每日平均差):配對評估日 {mt['pair_dates']},平均 {mt['mean_diff']} 個百分點,95% CI {mt['ci']}

**判定:{mt['verdict']}**

## 五種狀態:未來 20 日超額(相對同市場指數,百分點)
{_tbl(r['state_20'], STATES, lambda k: STATE_ZH[k])}

## 五種狀態:未來 5 日超額
{_tbl(r['state_5'], STATES, lambda k: STATE_ZH[k])}

## CrowdScore 每日五分位:未來 20 日超額(1 = 最不擁擠)
{_tbl(r['quintile_20'], [1, 2, 3, 4, 5], lambda k: f'Q{k}')}

## 題材層:theme_crowd 五分位的 20 日題材等權超額({r['themes_used']} 個題材)
{json.dumps(r['theme_quintile_20'], ensure_ascii=False)}

## 交叉矩陣
{r['cross_matrix']}
"""


if __name__ == "__main__":
    o = run()
    print(f"[crowding] {VERSION} {o['period']} 評估日 {o['eval_dates']} 筆 {o['records']} → {o['main_test']}")
    sys.exit(0)
