# -*- coding: utf-8 -*-
"""共識策略回測 v2026-11-30-csbt —— 只描述歷史統計,不構成買賣建議。

訊號:verification_ledger.json(雷達 A/D 區標記)∪ consensus_history/(每日 A 區,含來源)。
共識四類,各最多 1 票:敘事(關鍵字暴增 / wiki / wiki_preferment / 題材群聚,同源只算 1)、
硬事件(題材含「重訊:」)、國際(當日 G 區雙邊確認的題材)、資金(當日三大法人合計買超)。
訊號日 = 標記日(盤後才知道)→ 最早下一個交易日開盤進場。

策略(參數網格寫在 consensus_bt_config.json,2026-11-30 登記):
  S1 共識回檔、S2 共識錯殺、S3 事件窗、B1 追價突破(對照);每個策略另跑 B0(同題材籃子隨機日期、同規則)。
價格:ohlc_hist/(ohlc_fetch.py,未還原價;缺資料就跳過,不插補)。指數:theme_page/cache/_TAIEX.json。
輸出:backtest_out/consensus_bt.json。
"""
import datetime as dt
import glob
import json
import os
import random
import re
import statistics as st
import sys
from collections import defaultdict

CFG_FILE = "consensus_bt_config.json"
OUT = os.path.join("backtest_out", "consensus_bt.json")


def _load(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ------------------------------------------------------------------ 資料
class Bars:
    """單一股票的日 K,依交易日排序;所有指標只用 ≤ 指定日的資料。"""

    def __init__(self, m):
        self.d = sorted(m)
        self.ix = {d: i for i, d in enumerate(self.d)}
        self.o = [m[d][0] for d in self.d]
        self.h = [m[d][1] for d in self.d]
        self.l = [m[d][2] for d in self.d]
        self.c = [m[d][3] for d in self.d]
        self.v = [m[d][5] if len(m[d]) > 5 else 0 for d in self.d]

    def first_after(self, day):
        for i, d in enumerate(self.d):
            if d > day:
                return i
        return None

    def last_on_or_before(self, day):
        j = None
        for i, d in enumerate(self.d):
            if d <= day:
                j = i
            else:
                break
        return j

    def ma(self, i, n):
        return None if i is None or i + 1 < n else sum(self.c[i + 1 - n:i + 1]) / n

    def atr(self, i, n=14):
        if i is None or i < n:
            return None
        tr = [max(self.h[j] - self.l[j], abs(self.h[j] - self.c[j - 1]), abs(self.l[j] - self.c[j - 1])) for j in range(i + 1 - n, i + 1)]
        return sum(tr) / n

    def avg_value(self, i, n=20):
        if i is None or i + 1 < n:
            return None
        return sum(self.v[i + 1 - n:i + 1]) / n


def theme_tokens(s):
    out = set()
    for t in re.split(r"[、,/]", s or ""):
        t = t.strip()
        if t and not t.startswith("重訊"):
            out.add(t)
    return out


def load_events(base, cfg):
    """→ [{code, date, types, hard, themes, sources}];同一檔同一天合併。"""
    ev = {}
    for x in _load(os.path.join(base, "verification_ledger.json"), []):
        d, c = x.get("flagged_date"), str(x.get("code", ""))
        if not d or d < cfg["signal_start"] or not re.match(r"^\d{4}$", c):
            continue
        e = ev.setdefault((c, d), {"code": c, "date": d, "types": set(), "hard": False, "themes": set(), "sources": set()})
        e["types"].add(x.get("detection_type"))
        e["hard"] |= "重訊" in (x.get("theme") or "")
        e["themes"] |= theme_tokens(x.get("theme"))
    for p in sorted(glob.glob(os.path.join(base, "consensus_history", "2*.json"))):
        h = _load(p, {})
        d = h.get("date")
        if not d or d < cfg["signal_start"]:
            continue
        for a in h.get("A", []):
            c = str(a.get("code", ""))
            if not re.match(r"^\d{4}$", c):
                continue
            e = ev.setdefault((c, d), {"code": c, "date": d, "types": set(), "hard": False, "themes": set(), "sources": set()})
            e["types"].add("A")
            e["sources"] |= set(a.get("sources") or [])
            e["hard"] |= any("mops" in s or "重訊" in s for s in a.get("sources") or [])
            e["themes"] |= set(a.get("themes") or [])
    return [ev[k] for k in sorted(ev)]


def load_context(base):
    insti = {}
    for p in glob.glob(os.path.join(base, "insti_daily", "2*.json")):
        o = _load(p, {})
        m = {}
        for mk in ("twse", "tpex"):
            m.update(o.get(mk) or {})
        insti[os.path.basename(p)[:8]] = m
    gh = {}
    for p in glob.glob(os.path.join(base, "consensus_history", "2*.json")):
        h = _load(p, {})
        gh[h.get("date") or os.path.basename(p)[:8]] = {g["theme"] for g in h.get("G", []) if g.get("dual_confirmed")}
    disloc = {}
    for p in glob.glob(os.path.join(base, "daily_2*.json")):
        it = ((_load(p, {}).get("disloc") or {}).get("items")) or []
        disloc[os.path.basename(p)[6:14]] = {str(x.get("stock_id")): x.get("drawdown") for x in it}
    return insti, gh, disloc


def consensus(e, insti, gh):
    """四類各 1 票。資金 / 國際缺資料時記 None(不當成 0 票以外的東西,但會標註)。"""
    narr = 1  # 所有事件都至少有敘事(雷達本身);wiki + wiki_preferment 同源,不加票
    hard = 1 if e["hard"] else 0
    fund = None
    if e["date"] in insti:
        r = insti[e["date"]].get(e["code"])
        fund = 1 if (r and len(r) > 3 and (r[3] or 0) > 0) else 0
    intl = None
    if e["date"] in gh:
        g = gh[e["date"]]
        intl = 1 if any(t == x or (len(x) >= 2 and x in t) for t in e["themes"] for x in g) else 0
    return {"narr": narr, "hard": hard, "fund": fund, "intl": intl, "level": narr + hard + (fund or 0) + (intl or 0)}


# ------------------------------------------------------------------ 交易
def costs(cfg):
    c = cfg["cost"]
    fee = c["fee_rate"] * c["fee_discount"]
    return fee + c["slippage"], fee + c["sell_tax"] + c["slippage"]


def net_ret(entry, exit_, cost):
    buy, sell = cost
    return (exit_ * (1 - sell) / (entry * (1 + buy)) - 1) * 100


def tradeable(b, ei, signal_i, cfg):
    """進場日不可漲停開盤;訊號日 20 日均成交值要夠。"""
    if ei is None or ei < 1:
        return False
    if b.o[ei] >= b.c[ei - 1] * cfg["limit_up_open_ratio"]:
        return False
    av = b.avg_value(signal_i)
    return av is not None and av >= cfg["min_avg_value_20d"]


def manage(b, ei, entry, stop, cfg):
    """2R 停利 / 停損 / 收盤跌破 MA20 隔日開盤出 / 時間停損。同一根同時碰到停損與停利 → 視為停損(保守)。"""
    ex = cfg["exits"]
    R = entry - stop
    target = entry + ex["target_R"] * R
    last = min(len(b.d) - 1, ei + ex["time_stop_days"] - 1)
    i = ei
    while i <= last:
        o = b.o[i] if i > ei else entry
        if i > ei and o <= stop:
            return i, o, "gap_stop"
        if b.l[i] <= stop:
            return i, stop, "stop"
        if i > ei and o >= target:
            return i, o, "gap_target"
        if b.h[i] >= target:
            return i, target, "target"
        m = b.ma(i, ex["ma_exit"])
        if m is not None and b.c[i] < m:
            if i + 1 < len(b.d):
                return i + 1, b.o[i + 1], "ma_break"
            return i, b.c[i], "ma_break_close"
        i += 1
    if last < ei + ex["time_stop_days"] - 1:
        return None   # 還沒走完(資料到今天為止),不計
    return last, b.c[last], "time"


def mk_trade(b, e_date, ei, entry, xi, xp, why, R, cost):
    return {"signal": e_date, "entry_date": b.d[ei], "exit_date": b.d[xi], "entry": entry, "exit": xp, "why": why,
            "hold": xi - ei + 1, "ret0": (xp / entry - 1) * 100, "ret": net_ret(entry, xp, cost),
            "R": R, "r0": (xp - entry) / R if R else None, "r": (net_ret(entry, xp, cost) / 100 * entry) / R if R else None}


def s3(b, d, cfg, cost, hold):
    si = b.last_on_or_before(d)
    ei = b.first_after(d)
    if si is None or ei is None or not tradeable(b, ei, si, cfg):
        return None
    xi = ei + hold - 1
    if xi >= len(b.d):
        return None
    atr = b.atr(si)
    return mk_trade(b, d, ei, b.o[ei], xi, b.c[xi], "time", atr, cost)


def s1(b, d, cfg, cost, N, k):
    si = b.last_on_or_before(d)
    t0 = b.first_after(d)
    if si is None or t0 is None:
        return None
    for t in range(t0, min(len(b.d) - 1, t0 + N)):   # 觸發日 t 最晚是訊號後第 N 個交易日;進場 t+1
        m, a = b.ma(t, 20), b.atr(t)
        if m is None or a is None:
            continue
        # 回測到 MA20 附近(最低價 ≤ MA20 + 1 ATR)、收盤守住 MA20、收紅。
        # 2026-11-30 實作修正(非參數變更):第一版寫成「收盤 ≥ MA20 − 1 ATR」,與出場條件「收盤跌破 MA20」矛盾(進場當天就會被出場)
        if b.l[t] <= m + a and b.c[t] >= m and b.c[t] > b.o[t]:
            ei = t + 1
            if not tradeable(b, ei, t, cfg):
                return None
            entry, stop = b.o[ei], m - k * a
            if entry <= stop:
                return None
            r = manage(b, ei, entry, stop, cfg)
            return mk_trade(b, d, ei, entry, r[0], r[1], r[2], entry - stop, cost) if r else None
    return None


def s2(b, d, cfg, cost, disloc_day):
    p = cfg["strategies"]["S2"]
    dd = (disloc_day or {}).get(b._code)
    if dd is None or dd < p["min_drawdown"]:
        return None
    si = b.last_on_or_before(d)
    ei = b.first_after(d)
    if si is None or ei is None or si + 1 < p["stop_lookback"] or not tradeable(b, ei, si, cfg):
        return None
    entry, stop = b.o[ei], min(b.l[si + 1 - p["stop_lookback"]:si + 1])
    if entry <= stop:
        return None
    r = manage(b, ei, entry, stop, cfg)
    return mk_trade(b, d, ei, entry, r[0], r[1], r[2], entry - stop, cost) if r else None


def b1(b, d, cfg, cost):
    p = cfg["strategies"]["B1"]
    t0 = b.first_after(d)
    if t0 is None:
        return None
    for t in range(t0, min(len(b.d) - 1, t0 + p["window"])):
        if t < p["lookback"]:
            continue
        if b.c[t] > max(b.c[t - p["lookback"]:t]):
            ei = t + 1
            a = b.atr(t)
            if a is None or not tradeable(b, ei, t, cfg):
                return None
            entry = b.o[ei]
            stop = entry - p["stop_atr"] * a
            r = manage(b, ei, entry, stop, cfg)
            return mk_trade(b, d, ei, entry, r[0], r[1], r[2], entry - stop, cost) if r else None
    return None


# ------------------------------------------------------------------ 統計
def boot_ci(trades, key, n_boot, rng):
    by = defaultdict(list)
    for t in trades:
        by[t["signal"]].append(t[key])
    days = sorted(by)
    if len(days) < 2:
        return None
    ms = []
    for _ in range(n_boot):
        pick = [by[days[rng.randrange(len(days))]] for _ in days]
        flat = [x for g in pick for x in g]
        ms.append(sum(flat) / len(flat))
    ms.sort()
    return [round(ms[int(0.025 * n_boot)], 2), round(ms[int(0.975 * n_boot) - 1], 2)]


def summarize(trades, key_ret, key_r, cfg, rng, b0=None, idx=None):
    if not trades:
        return {"n": 0, "dates": 0}
    rets = [t[key_ret] for t in trades]
    wins = [x for x in rets if x > 0]
    loss = [-x for x in rets if x <= 0]
    W = st.mean(wins) if wins else 0.0
    L = st.mean(loss) if loss else 0.0
    rs = [t[key_r] for t in trades if t[key_r] is not None]
    eq, peak, mdd = 0.0, 0.0, 0.0
    for t in sorted(trades, key=lambda x: (x["exit_date"], x["signal"])):
        eq += t[key_r] or 0
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    out = {"n": len(trades), "dates": len({t["signal"] for t in trades}), "win": round(100 * len(wins) / len(rets), 1),
           "W_pct": round(W, 2), "L_pct": round(L, 2), "WL": round(W / L, 2) if L else None,
           "E_pct": round(st.mean(rets), 2), "E_R": round(st.mean(rs), 3) if rs else None,
           "PF": round(sum(wins) / sum(loss), 2) if loss and sum(loss) > 0 else None,
           "MDD_R": round(mdd, 2), "avg_hold": round(st.mean(t["hold"] for t in trades), 1),
           "p_star": round(100 * L / (W + L), 1) if (W + L) else None,
           "ci_pct": boot_ci(trades, key_ret, cfg["bootstrap"], rng),
           "exits": {k: sum(1 for t in trades if t["why"] == k) for k in sorted({t["why"] for t in trades})}}
    if idx:
        ex = []
        for t in trades:
            a, b_ = idx.get(t["entry_date"]), idx.get(t["exit_date"])
            if a and b_:
                ex.append(t[key_ret] - (b_ / a - 1) * 100)
        out["vs_index_pct"] = round(st.mean(ex), 2) if ex else None
    if b0:
        out["vs_b0_pct"] = round(out["E_pct"] - st.mean(t[key_ret] for t in b0), 2)
        out["b0_n"] = len(b0)
    return out


def status_of(m, cfg):
    if (m.get("n") or 0) < cfg["min_n"] or (m.get("dates") or 0) < cfg["min_dates"]:
        return "樣本不足"
    ci = m.get("ci_pct")
    if not ci:
        return "樣本不足"
    if ci[0] > 0:
        return "為正"
    if ci[1] < 0:
        return "較差"
    return "未證明"


# ------------------------------------------------------------------ 主程式
def run(base=".", now=None):
    cfg = _load(os.path.join(base, CFG_FILE), None)
    rng_seed = cfg["seed"]
    cost = costs(cfg)
    cost0 = (0.0, 0.0)
    idx = {d.replace("-", ""): v for d, v in (_load(os.path.join(base, "theme_page", "cache", "_TAIEX.json"), {}).get("px") or [])}
    TD = sorted(idx)
    bars = {}
    for p in glob.glob(os.path.join(base, "ohlc_hist", "[0-9]*.json")):
        c = os.path.basename(p)[:-5]
        m = _load(p, {})
        if len(m) >= 25:
            b = Bars(m)
            b._code = c
            bars[c] = b
    events = load_events(base, cfg)
    insti, gh, disloc = load_context(base)
    for e in events:
        e["cons"] = consensus(e, insti, gh)
    ev_ok = [e for e in events if e["code"] in bars]
    # 題材籃子(B0 用):同一個題材詞出現過的股票
    basket = defaultdict(set)
    for e in ev_ok:
        for t in e["themes"]:
            basket[t].add(e["code"])
    all_codes = sorted(bars)
    pool_days = [d for d in TD if d >= cfg["signal_start"]]

    S = cfg["strategies"]
    grid = [("S1", {"N": N, "k": k}) for N in S["S1"]["N"] for k in S["S1"]["k"]] + [("S2", {})] + \
           [("S3", {"hold": h}) for h in S["S3"]["hold"]] + [("B1", {})]

    def fn(name, prm, b, d, c_):
        if name == "S1":
            return s1(b, d, cfg, c_, prm["N"], prm["k"])
        if name == "S2":
            return s2(b, d, cfg, c_, disloc.get(d))
        if name == "S3":
            return s3(b, d, cfg, c_, prm["hold"])
        return b1(b, d, cfg, c_)

    in_group = {"ALL": lambda e: True, "C2+": lambda e: e["cons"]["level"] >= 2, "C3": lambda e: e["cons"]["level"] >= 3}
    dates_sorted = sorted({e["date"] for e in ev_ok})
    cut = dates_sorted[int(len(dates_sorted) * cfg["split_is_frac"])] if dates_sorted else None
    results = []
    for name, prm in grid:
        rng = random.Random(f"{rng_seed}-{name}-{json.dumps(prm, sort_keys=True)}")
        tr, tr0, b0 = [], [], []
        for e in ev_ok:
            b = bars[e["code"]]
            t = fn(name, prm, b, e["date"], cost)
            if not t:
                continue
            t0 = fn(name, prm, b, e["date"], cost0)
            t["group"] = {g: f(e) for g, f in in_group.items()}
            t["cons"] = e["cons"]
            tr.append(t)
            if t0:
                t0["group"] = t["group"]
                tr0.append(t0)
            # B0:同題材籃子、隨機日期、同規則(S2 的錯殺名單條件改用該隨機日當天的名單)
            peers = sorted(set().union(*[basket[x] for x in e["themes"]]) if e["themes"] else set()) or all_codes
            for _ in range(cfg["b0_draws_per_event"]):
                pc = peers[rng.randrange(len(peers))]
                pdd = pool_days[rng.randrange(len(pool_days))]
                bt = fn(name, prm, bars[pc], pdd, cost)
                if bt:
                    bt["group"] = t["group"]
                    b0.append(bt)
        for g in cfg["groups"]:
            T = [t for t in tr if t["group"][g]]
            T0 = [t for t in tr0 if t["group"][g]]
            B = [t for t in b0 if t["group"][g]]
            srng = random.Random(f"{rng_seed}-{name}-{g}")

            def three(X, kr, krr, BB):
                return {"all": summarize(X, kr, krr, cfg, srng, BB, idx),
                        "is": summarize([t for t in X if cut and t["signal"] < cut], kr, krr, cfg, srng,
                                        [t for t in BB if cut and t["signal"] < cut] if BB else None, idx),
                        "oos": summarize([t for t in X if cut and t["signal"] >= cut], kr, krr, cfg, srng,
                                         [t for t in BB if cut and t["signal"] >= cut] if BB else None, idx)}
            res = {"strategy": name, "label": S[name]["label"], "params": prm, "group": g,
                   "cost": three(T, "ret", "r", B), "cost0": three(T0, "ret0", "r0", None),
                   "b0": summarize(B, "ret", "r", cfg, srng)}
            res["status"] = status_of(res["cost"]["oos"], cfg)
            results.append(res)

    lv = defaultdict(int)
    for e in ev_ok:
        lv[e["cons"]["level"]] += 1
    out = {"version": cfg["version"], "registered": cfg["registered"],
           "generated_at": (now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))).isoformat(timespec="seconds"),
           "period": [dates_sorted[0], dates_sorted[-1]] if dates_sorted else None, "split_cut": cut,
           "grid_size": len(grid), "groups": cfg["groups"], "events": len(events), "events_with_prices": len(ev_ok),
           "level_counts": {str(k): v for k, v in sorted(lv.items())},
           "fund_known": sum(e["cons"]["fund"] is not None for e in ev_ok),
           "intl_known": sum(e["cons"]["intl"] is not None for e in ev_ok),
           "notes": ["只描述歷史統計,不構成買賣建議",
                     "主結果 = 實際成本、後段樣本(依訊號日前 70% / 後 30% 切分);後段樣本數 < 30 或訊號日 < 30 → 樣本不足",
                     "成本:手續費 × 折扣 + 證交稅 + 滑價,費率需核對現行規定",
                     "未還原價;漲停開盤與 20 日均成交值 < 2,000 萬排除;處置股未排除(沒有資料)",
                     "國際端與來源組成從 2026-11-30 起才開始每日存檔,之前的事件國際票記為不明"],
           "results": results}
    os.makedirs(os.path.join(base, "backtest_out"), exist_ok=True)
    with open(os.path.join(base, OUT), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


def print_summary(o):
    print(f"[csbt] {o['version']} 期間 {o['period']} 切分 {o['split_cut']} 事件 {o['events']}(有價格 {o['events_with_prices']})"
          f" 等級 {o['level_counts']} 資金已知 {o['fund_known']} 國際已知 {o['intl_known']} 網格 {o['grid_size']}")
    for r in o["results"]:
        a, s = r["cost"]["all"], r["cost"]["oos"]
        print(f"  {r['strategy']} {json.dumps(r['params'])} {r['group']:4s} | 全部 n={a.get('n')} E={a.get('E_pct')} vsB0={a.get('vs_b0_pct')}"
              f" | 後段 n={s.get('n')} 日={s.get('dates')} 勝率={s.get('win')} E={s.get('E_pct')}% E_R={s.get('E_R')} CI={s.get('ci_pct')}"
              f" vsB0={s.get('vs_b0_pct')} → {r['status']}")


if __name__ == "__main__":
    print_summary(run())
    sys.exit(0)
