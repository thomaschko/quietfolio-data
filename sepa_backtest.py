# -*- coding: utf-8 -*-
"""創新高動能突破回測 —— v2026-12-20-sepa(方法見 docs/prereg_sepa.md,登記於看結果之前)

訊號:stage2 + near_high + RS ≥ 70 + 帶量突破(sepa_newhigh 同一套 CFG),t+1 開盤進場;同檔 20 日內只算第一個。
出場:−7% 停損(盤中觸及;跳空以開盤)、+2R 後停損移到進場價、收盤跌破 50 日均線 → 次日開盤、最多 60 日;來回成本 0.585%。
主檢定:訊號報酬 − 同日同產業隨機 5 檔(同規則)平均;後段 30% 訊號日;以訊號日群集 bootstrap 2,000 次(seed 20261220)。
只描述歷史統計,不構成買賣建議。
"""
import bisect
import datetime as dt
import json
import os
import random
import statistics as S
import sys

import ohlc_full as OF
import sepa_newhigh as SN

VERSION = "v2026-12-20-sepa-bt"
OUT = os.path.join("backtest_out", "sepa_bt.json")
BT = {"stop": 7.0, "breakeven_r": 2.0, "max_hold": 60, "cost": 0.585, "dedup_days": 20, "baseline_n": 5,
      "oos_frac": 0.3, "min_dates": 30, "boot": 2000, "seed": 20261220, "staggered": [[4.0, 0.5], [8.0, 0.5]],
      "min_group": 10}


def _sma_series(vals, n):
    out, s = [None] * len(vals), 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def _locked(r):
    return r[1] == r[2] == r[3] == r[4]


def _limit(rows, i, up):
    """一字漲停 / 跌停鎖死(開高低收相同,且相對前一天收盤 ±9% 以上)"""
    if i <= 0 or not _locked(rows[i]) or not rows[i - 1][4]:
        return False
    ch = rows[i][4] / rows[i - 1][4] - 1
    return ch >= 0.09 if up else ch <= -0.09


def _exit_open(rows, i, last):
    """要在第 i 天開盤出場;一字跌停鎖死賣不掉 → 順延到下一個沒有鎖死的交易日開盤(審查 F5)"""
    while i < len(rows) - 1 and _limit(rows, i, up=False):
        i += 1
    return rows[min(i, len(rows) - 1)][1], i


UNFILLED = "unfilled"


def simulate(rows, i_entry, sma50, staggered=None, cfg=BT):
    """rows 還原日 K;i_entry = 進場那天(開盤進場)。→ (報酬 % 含成本, 持有天數);
    進場日一字漲停買不到 → (None, UNFILLED)(審查 F5)"""
    if i_entry >= len(rows):
        return None
    if _limit(rows, i_entry, up=True):
        return None, UNFILLED
    entry = rows[i_entry][1]
    if not entry:
        return None
    stop = entry * (1 - cfg["stop"] / 100)
    risk = entry - stop
    legs = [[p, w] for p, w in (staggered or [[cfg["stop"], 1.0]])]
    left, pnl = 1.0, 0.0
    be = False
    last = min(len(rows) - 1, i_entry + cfg["max_hold"] - 1)
    for i in range(i_entry, last + 1):
        o, h, l, c = rows[i][1], rows[i][2], rows[i][3], rows[i][4]
        locked_dn = _limit(rows, i, up=False)
        if be:
            if l <= entry:
                if locked_dn:                                   # 跌停鎖死 → 順延
                    px, k = _exit_open(rows, i + 1, last)
                    return pnl + left * (px / entry - 1) * 100 - cfg["cost"], k - i_entry + 1
                px = min(o, entry) if i > i_entry else entry
                return pnl + left * (px / entry - 1) * 100 - cfg["cost"], i - i_entry + 1
        else:
            hit = [leg for leg in legs if l <= entry * (1 - leg[0] / 100)]
            if hit and locked_dn:
                px, k = _exit_open(rows, i + 1, last)
                for leg in hit:
                    pnl += leg[1] * (px / entry - 1) * 100
                    left -= leg[1]
                    legs.remove(leg)
                if left <= 1e-9:
                    return pnl - cfg["cost"], k - i_entry + 1
            else:
                for leg in hit:
                    sp = entry * (1 - leg[0] / 100)
                    px = min(o, sp) if i > i_entry else sp
                    pnl += leg[1] * (px / entry - 1) * 100
                    left -= leg[1]
                    legs.remove(leg)
            if left <= 1e-9:
                return pnl - cfg["cost"], i - i_entry + 1
        if not be and h >= entry + cfg["breakeven_r"] * risk:
            be = True
        if sma50[i] is not None and c < sma50[i] and i < last:
            px, k = _exit_open(rows, i + 1, last)
            return pnl + left * (px / entry - 1) * 100 - cfg["cost"], k - i_entry + 1
    return pnl + left * (rows[last][4] / entry - 1) * 100 - cfg["cost"], last - i_entry + 1


def boot_ci(groups, n, seed):
    """groups: {date: [超額]} → 群集 bootstrap 平均的 95% CI"""
    keys = list(groups)
    if not keys:
        return None
    rnd = random.Random(seed)
    means = []
    for _ in range(n):
        smp = [x for k in (rnd.choice(keys) for _ in keys) for x in groups[k]]
        means.append(sum(smp) / len(smp))
    means.sort()
    return [round(means[int(0.025 * n)], 2), round(means[int(0.975 * n) - 1], 2)]


def describe(rets):
    if not rets:
        return {"n": 0}
    w = [r for r in rets if r > 0]
    l = [r for r in rets if r <= 0]
    eq, peak, mdd = 0.0, 0.0, 0.0
    for r in rets:                                      # 等權逐筆累積(百分點相加)
        eq += r
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    return {"n": len(rets), "win_pct": round(len(w) / len(rets) * 100, 1),
            "avg_win": round(S.mean(w), 2) if w else None, "avg_loss": round(S.mean(l), 2) if l else None,
            "payoff": round(S.mean(w) / -S.mean(l), 2) if w and l and S.mean(l) < 0 else None,
            "expectancy": round(S.mean(rets), 2), "max_drawdown_pp": round(mdd, 1)}


def run(base=".", now=None):
    print(f"[sepa-bt] {VERSION}")
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    data = OF.load_ohlc(base)
    adj, taiex, fund, ind = SN.load_adj(base), SN.load_taiex(base), SN.load_fund(base), SN.load_industry(base)
    cfg = SN.CFG
    series = {}
    for code, s in data.items():
        rows = SN.adjust(s["rows"], adj.get(code))
        if len(rows) >= cfg["sma_slow"] + cfg["sma_slow_rising_days"] + 5:
            series[code] = rows
    alldays = sorted({r[0] for rows in series.values() for r in rows})
    if len(alldays) < 300:
        res = {"version": VERSION, "generated_at": now.isoformat(timespec="seconds"), "status": "資料不足",
               "days": len(alldays), "note": "全市場日 K 不足 300 天,等回補完成"}
        os.makedirs(os.path.dirname(os.path.join(base, OUT)), exist_ok=True)
        json.dump(res, open(os.path.join(base, OUT), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        return res
    # 每日 RS 原始值(全宇宙排名用)
    rsraw, pre = {}, {}
    for code, rows in series.items():
        c = [r[4] for r in rows]
        v = [r[5] for r in rows]
        val = [r[6] for r in rows]
        s50, s200 = _sma_series(c, cfg["sma_fast"]), _sma_series(c, cfg["sma_slow"])
        va = _sma_series(v, cfg["vol_avg_days"])
        val20 = _sma_series(val, 20)
        pre[code] = (s50, s200, va, val20)
        for i in range(252, len(rows)):
            if val20[i] is None or val20[i] < cfg["min_value_20d"]:      # 審查 F3:RS 母體同頁面(只放通過流動性門檻的股票)
                continue
            x, ws = 0.0, 0.0
            for n, wt in cfg["rs_weights"]:
                x += wt * (c[i] / c[i - n] - 1)
                ws += wt
            rsraw.setdefault(rows[i][0], []).append(x / ws)
    for d in rsraw:
        rsraw[d].sort()
    signals, universe_by_day, unfilled = [], {}, []
    for code, rows in series.items():
        s50, s200, va, val20 = pre[code]
        c = [r[4] for r in rows]
        last_sig = -999
        for i in range(252, len(rows) - 1):
            if val20[i] is None or val20[i] < cfg["min_value_20d"]:
                continue
            d = rows[i][0]
            universe_by_day.setdefault(d, []).append(code)
            if not (s50[i] and s200[i] and c[i] > s50[i] and c[i] > s200[i] and s200[i - cfg["sma_slow_rising_days"]]
                    and s200[i] > s200[i - cfg["sma_slow_rising_days"]]):
                continue
            hi52 = max(r[2] for r in rows[i - 251:i + 1])
            if c[i] < hi52 * (1 - cfg["near_high_pct"] / 100):
                continue
            if not va[i - 1] or rows[i][5] < cfg["breakout_vol_mult"] * va[i - 1]:     # 審查 F13:均量不含當天
                continue
            b = SN.base_vcp(rows[:i + 1], cfg)
            if not b or not b.get("in_base"):
                continue
            piv = b["pivot"]
            if not (c[i] > piv and c[i - 1] <= piv and (c[i] / piv - 1) * 100 <= cfg["max_extended_pct"]):
                continue
            x, ws = 0.0, 0.0
            for n, wt in cfg["rs_weights"]:
                x += wt * (c[i] / c[i - n] - 1)
                ws += wt
            arr = rsraw.get(d) or []
            rs = max(1, min(99, round(bisect.bisect_right(arr, x / ws) / len(arr) * 99))) if arr else 0
            if rs < cfg["rs_min"] or i - last_sig < BT["dedup_days"]:
                continue
            last_sig = i
            f = SN.fund_metrics(fund.get(code) or [], d)
            tx = taiex.get(d)
            tds = sorted(k for k in taiex if k <= d)[-200:]
            mkt_up = bool(tx and len(tds) == 200 and tx > sum(taiex[k] for k in tds) / 200)
            r_main = simulate(rows, i + 1, s50)
            r_stag = simulate(rows, i + 1, s50, BT["staggered"])
            if r_main is None:
                continue
            if r_main[1] == UNFILLED:                                 # 審查 F5:進場日一字漲停買不到 → 不算,另記筆數
                unfilled.append({"date": d, "code": code})
                last_sig = i
                continue
            signals.append({"date": d, "code": code, "i": i, "ret": round(r_main[0], 3), "hold": r_main[1],
                            "ret_staggered": round(r_stag[0], 3) if r_stag else None,
                            "eps20": bool(f and f["eps_yoy"] is not None and f["eps_yoy"] >= cfg["eps_yoy_min"]),
                            "vcp": bool(b.get("contracting")), "vol_dry": bool(b.get("vol_dry")), "mkt_above200": mkt_up})
    # 隨機對照:同日同產業 5 檔(同規則)
    rnd = random.Random(BT["seed"])
    idx = {code: {r[0]: j for j, r in enumerate(rows)} for code, rows in series.items()}
    for sg in signals:
        pool = [c for c in universe_by_day.get(sg["date"], []) if c != sg["code"] and ind.get(c) == ind.get(sg["code"])]
        if len(pool) < BT["baseline_n"]:
            pool = [c for c in universe_by_day.get(sg["date"], []) if c != sg["code"]]
        pick = rnd.sample(pool, min(BT["baseline_n"], len(pool)))
        rs_ = []
        for c in pick:
            j = idx[c].get(sg["date"])
            if j is None:
                continue
            r = simulate(series[c], j + 1, pre[c][0])
            if r and r[0] is not None:
                rs_.append(r[0])
        sg["base"] = round(S.mean(rs_), 3) if rs_ else None
        sg["excess"] = round(sg["ret"] - sg["base"], 3) if sg["base"] is not None else None
    signals.sort(key=lambda s: (s["date"], s["code"]))               # 審查 F1:回撤依進場日累積
    dates = sorted({s["date"] for s in signals})
    cut = dates[int(len(dates) * (1 - BT["oos_frac"]))] if dates else None
    oos = [s for s in signals if cut and s["date"] >= cut and s["excess"] is not None]
    groups = {}
    for s in oos:
        groups.setdefault(s["date"], []).append(s["excess"])
    ci = boot_ci(groups, BT["boot"], BT["seed"]) if len(groups) >= BT["min_dates"] else None
    verdict = "樣本不足" if len(groups) < BT["min_dates"] else \
        ("優於隨機" if ci[0] > 0 else "劣於隨機" if ci[1] < 0 else "沒有證據")

    def grp(key):
        out = {}
        for val in (True, False):
            rr = [s["ret"] for s in signals if s[key] == val]
            out["是" if val else "否"] = describe(rr) if len(rr) >= BT["min_group"] else {"n": len(rr)}
        return out
    res = {"version": VERSION, "prereg": "docs/prereg_sepa.md", "generated_at": now.isoformat(timespec="seconds"),
           "period": [alldays[252] if len(alldays) > 252 else None, alldays[-1]], "bt": BT,
           "n_signals": len(signals), "n_unfilled_limit_up": len(unfilled), "n_dates": len(dates), "oos_from": cut,
           "main": {"n": len(oos), "dates": len(groups),
                    "mean_excess": round(S.mean([s["excess"] for s in oos]), 2) if oos else None,
                    "ci95": ci, "verdict": verdict},
           "all": describe([s["ret"] for s in signals]), "oos": describe([s["ret"] for s in oos]),
           "baseline_all": describe([s["base"] for s in signals if s["base"] is not None]),
           "staggered": describe([s["ret_staggered"] for s in signals if s["ret_staggered"] is not None]),
           "drawdown_note": "最大回撤 = 依進場日把每筆報酬(百分點)逐筆相加的回撤,交易時間會重疊,不是投資組合回撤",
           "avg_hold": round(S.mean([s["hold"] for s in signals]), 1) if signals else None,
           "groups": {"EPS 年增 ≥ 20%": grp("eps20"), "波動收縮": grp("vcp"), "量縮": grp("vol_dry"), "大盤在 200 日均線上": grp("mkt_above200")},
           "recent_signals": signals[-30:],
           "notes": ["方法見預先登記文件;不因結果修改", "部位大小、加碼、汰弱留強未回測", "只描述歷史統計,不構成買賣建議"]}
    for s in res["recent_signals"]:
        s.pop("i", None)
    os.makedirs(os.path.join(base, "backtest_out"), exist_ok=True)
    json.dump(res, open(os.path.join(base, OUT), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return res


if __name__ == "__main__":
    r = run()
    print(json.dumps({k: r.get(k) for k in ("status", "period", "n_signals", "n_dates", "oos_from", "main", "all", "oos",
                                             "baseline_all", "staggered", "avg_hold")}, ensure_ascii=False))
    sys.exit(0)
