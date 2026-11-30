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

    def __init__(self, m, adj=None):
        # r1 [F8]:有還原係數就套用(係數 × 原始價 = 還原價);沒有的標 adjusted=False
        self.adjusted = bool(adj)
        if adj:
            segs = sorted((a.replace("-", ""), f) for a, f in adj)
            def fac(d):
                f = segs[0][1]
                for a, x in segs:
                    if a <= d:
                        f = x
                    else:
                        break
                return f
            m = {d: [v[0] * fac(d), v[1] * fac(d), v[2] * fac(d), v[3] * fac(d)] + list(v[4:]) for d, v in m.items()}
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
    # r1 [F2]:錯殺名單用「產生日 ≤ 訊號日」的版本(有些 daily_YYYYMMDD.json 是之後才重算覆寫的)
    snaps = []
    for p in glob.glob(os.path.join(base, "daily_2*.json")):
        dl = _load(p, {}).get("disloc") or {}
        it = dl.get("items") or []
        fd = os.path.basename(p)[6:14]
        gen = str(dl.get("generated") or "").replace("-", "")[:8] or fd
        snaps.append((max(fd, gen), {str(x.get("stock_id")): x.get("drawdown") for x in it}))
    snaps.sort(key=lambda x: x[0])
    return insti, gh, snaps


def disloc_asof(snaps, d):
    """訊號日 d 能看到的最新錯殺名單:可得日(檔名日與產生日較晚者)≤ d;沒有就回 None,不插補。"""
    best = None
    for avail, m in snaps:
        if avail <= d:
            best = m
        else:
            break
    return best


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
    pending = None
    while i <= len(b.d) - 1:
        # r1 [F5]:一字跌停(開=高=低=收 且 ≤ 前收 × 0.905)當天賣不掉 → 順延到第一個沒鎖死的交易日開盤
        locked = i > 0 and b.o[i] == b.h[i] == b.l[i] == b.c[i] and b.c[i] <= b.c[i - 1] * 0.905
        if pending:
            if locked:
                i += 1
                continue
            return i, b.o[i], pending
        if i > last:
            break
        if locked and i > ei and (b.l[i] <= stop or (b.ma(i, ex["ma_exit"]) or 0) > b.c[i] or i == last):
            pending = "locked_" + ("stop" if b.l[i] <= stop else "exit")
            i += 1
            continue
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
    if pending or last < ei + ex["time_stop_days"] - 1:
        return None   # 還沒走完 / 鎖死還沒賣掉(資料到今天為止),不計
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


def s1(b, d, cfg, cost, N, k, rule="r1"):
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
        floor = m if rule == "r1" else m - a      # r0 = 第一版(與出場條件矛盾),只用來存檔對照
        if b.l[t] <= m + a and b.c[t] >= floor and b.c[t] > b.o[t]:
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
    dd = (disloc_day or {}).get(b._code)   # disloc_day = 訊號日當時已產生的錯殺名單(disloc_asof)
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
def _q(ms, a):
    n = len(ms)
    return [round(ms[max(0, int((a / 2) * n))], 2), round(ms[min(n - 1, int((1 - a / 2) * n) - 1)], 2)]


def boot_ci(trades, key, n_boot, rng, alphas=(0.05,)):
    """以訊號日為單位重抽,回傳各 alpha 的 [下, 上](第一個是 95%)。"""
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
    out = [_q(ms, a) for a in alphas]
    return out[0] if len(out) == 1 else out


def excess_vs_b0d(trades, b0d, key, n_boot, rng, alphas):
    """r1 [F3/F4]:每個訊號日 = 當日事件平均 − 當日 B0d(同日、同題材籃子隨機股)平均;對訊號日重抽。"""
    ev, bb = defaultdict(list), defaultdict(list)
    for t in trades:
        ev[t["signal"]].append(t[key])
    for t in b0d or []:
        bb[t["signal"]].append(t[key])
    diffs = [st.mean(ev[d]) - st.mean(bb[d]) for d in sorted(ev) if bb.get(d)]
    if not diffs:
        return {"vs_b0d_pct": None, "vs_b0d_dates": 0}
    out = {"vs_b0d_pct": round(st.mean(diffs), 2), "vs_b0d_dates": len(diffs)}
    if len(diffs) >= 2:
        ms = sorted(st.mean(diffs[rng.randrange(len(diffs))] for _ in diffs) for _ in range(n_boot))
        out["vs_b0d_ci"] = _q(ms, alphas[0])
        out["vs_b0d_ci_bonf"] = _q(ms, alphas[1])
    return out


def summarize(trades, key_ret, key_r, cfg, rng, b0=None, idx=None, b0d=None, alphas=(0.05, 0.05)):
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
           "exits": {k: sum(1 for t in trades if t["why"] == k) for k in sorted({t["why"] for t in trades})},
           "unadjusted_trades": sum(1 for t in trades if not t.get("adjusted", True))}
    if idx:
        ex = []
        for t in trades:
            a, b_ = idx.get(t["entry_date"]), idx.get(t["exit_date"])
            if a and b_:
                ex.append(t[key_ret] - (b_ / a - 1) * 100)
        out["vs_index_pct"] = round(st.mean(ex), 2) if ex else None
    if b0:
        out["vs_b0_random_timing_pct"] = round(out["E_pct"] - st.mean(t[key_ret] for t in b0), 2)
        out["b0_n"] = len(b0)
    if b0d is not None:
        out.update(excess_vs_b0d(trades, b0d, key_ret, cfg["bootstrap"], rng, alphas))
        out["b0d_n"] = len(b0d)
    return out


def status_of(m, cfg, key="vs_b0d_ci"):
    """r1 [F3]:判定看「相對同日同籃子隨機股(B0d)的超額」的 CI,不看絕對報酬(避免大盤漲跌主導結論)。"""
    if (m.get("n") or 0) < cfg["min_n"] or (m.get("dates") or 0) < cfg["min_dates"] or (m.get("vs_b0d_dates") or 0) < cfg["min_dates"]:
        return "樣本不足"
    ci = m.get(key)
    if not ci:
        return "樣本不足"
    if ci[0] > 0:
        return "超額為正"
    if ci[1] < 0:
        return "超額較差"
    return "未證明"


def market_map(base):
    mk = dict(_load(os.path.join(base, "price_history", "market.json"), {}))
    mk.update((_load(os.path.join(base, "ohlc_hist", "_state.json"), {}).get("market")) or {})
    return mk


# ------------------------------------------------------------------ 主程式
def run(base=".", now=None, s1_rule="r1", out_path=OUT, only=None):
    cfg = _load(os.path.join(base, CFG_FILE), None)
    rng_seed = cfg["seed"]
    cost = costs(cfg)
    cost0 = (0.0, 0.0)
    idx = {d.replace("-", ""): v for d, v in (_load(os.path.join(base, "theme_page", "cache", "_TAIEX.json"), {}).get("px") or [])}
    TD = sorted(idx)
    adj = (_load(os.path.join(base, "adj_factors.json"), {}).get("stocks")) or {}
    bars = {}
    for p in glob.glob(os.path.join(base, "ohlc_hist", "[0-9]*.json")):
        c = os.path.basename(p)[:-5]
        m = _load(p, {})
        if len(m) >= 25:
            b = Bars(m, adj.get(c))
            b._code = c
            bars[c] = b
    events = load_events(base, cfg)
    insti, gh, dsnaps = load_context(base)
    for e in events:
        e["cons"] = consensus(e, insti, gh)
    ev_ok = [e for e in events if e["code"] in bars]
    # r1 [F6]:各市場的覆蓋率
    mk = market_map(base)
    cov = defaultdict(lambda: [0, 0])
    for e in events:
        k = mk.get(e["code"], "未知")
        cov[k][0] += 1
        cov[k][1] += e["code"] in bars
    coverage = {k: {"events": v[0], "with_prices": v[1], "ratio": round(v[1] / v[0], 3) if v[0] else None} for k, v in sorted(cov.items())}
    # 上櫃覆蓋率:市場不明又沒價格的事件也算進分母(保守)
    tp, un = coverage.get("TPEx") or {"events": 0, "with_prices": 0}, coverage.get("未知") or {"events": 0, "with_prices": 0}
    den = tp["events"] + (un["events"] - un["with_prices"])
    tpex_ok = bool(den and tp["with_prices"] / den >= 0.8)
    tw = coverage.get("TWSE") or {"events": 0, "with_prices": 0}
    twse_ok = bool(tw["events"] and tw["with_prices"] / tw["events"] >= 0.8)
    basket = defaultdict(set)
    for e in ev_ok:
        for t in e["themes"]:
            basket[t].add(e["code"])
    all_codes = sorted(bars)
    pool_days = [d for d in TD if d >= cfg["signal_start"]]

    S = cfg["strategies"]
    grid = [("S1", {"N": N, "k": k}) for N in S["S1"]["N"] for k in S["S1"]["k"]] + [("S2", {})] + \
           [("S3", {"hold": h}) for h in S["S3"]["hold"]] + [("B1", {})]
    if only:
        grid = [g for g in grid if g[0] in only]
    n_tests = len(grid) * len(cfg["groups"])
    alphas = (0.05, 0.05 / n_tests)

    def fn(name, prm, b, d, c_):
        if name == "S1":
            t = s1(b, d, cfg, c_, prm["N"], prm["k"], s1_rule)
        elif name == "S2":
            t = s2(b, d, cfg, c_, disloc_asof(dsnaps, d))
        elif name == "S3":
            t = s3(b, d, cfg, c_, prm["hold"])
        else:
            t = b1(b, d, cfg, c_)
        if t:
            t["adjusted"] = b.adjusted
        return t

    in_group = {"ALL": lambda e: True, "C2+": lambda e: e["cons"]["level"] >= 2, "C3": lambda e: e["cons"]["level"] >= 3}
    dates_sorted = sorted({e["date"] for e in ev_ok})
    cut = dates_sorted[int(len(dates_sorted) * cfg["split_is_frac"])] if dates_sorted else None
    results = []
    for name, prm in grid:
        rng = random.Random(f"{rng_seed}-{name}-{json.dumps(prm, sort_keys=True)}")
        tr, tr0, b0, b0d = [], [], [], []
        for e in ev_ok:
            b = bars[e["code"]]
            t = fn(name, prm, b, e["date"], cost)
            if not t:
                continue
            t0 = fn(name, prm, b, e["date"], cost0)
            t["group"] = {g: f(e) for g, f in in_group.items()}
            tr.append(t)
            if t0:
                t0["group"] = t["group"]
                tr0.append(t0)
            peers = sorted(set().union(*[basket[x] for x in e["themes"]]) if e["themes"] else set()) or all_codes
            peers_x = [c for c in peers if c != e["code"]] or [c for c in all_codes if c != e["code"]]
            for _ in range(cfg["b0_draws_per_event"]):
                # B0(隨機時機):同題材籃子、隨機日期、同規則
                pc = peers[rng.randrange(len(peers))]
                pdd = pool_days[rng.randrange(len(pool_days))]
                bt = fn(name, prm, bars[pc], pdd, cost)
                if bt:
                    bt["group"] = t["group"]
                    b0.append(bt)
                # B0d(同日):同題材籃子的其他股票、同一個訊號日、同規則 → 只衡量「選股」
                qc = peers_x[rng.randrange(len(peers_x))]
                bd = fn(name, prm, bars[qc], e["date"], cost)
                if bd:
                    bd["group"] = t["group"]
                    b0d.append(bd)
        for g in cfg["groups"]:
            T = [t for t in tr if t["group"][g]]
            T0 = [t for t in tr0 if t["group"][g]]
            B = [t for t in b0 if t["group"][g]]
            BD = [t for t in b0d if t["group"][g]]
            srng = random.Random(f"{rng_seed}-{name}-{g}")

            def part(X, lo, hi):
                return [t for t in X if cut and lo(t["signal"])] if X is not None else None

            def three(X, kr, krr, BB, BBD):
                before, after = (lambda d: d < cut), (lambda d: d >= cut)
                return {"all": summarize(X, kr, krr, cfg, srng, BB, idx, BBD, alphas),
                        "is": summarize(part(X, before, None), kr, krr, cfg, srng, part(BB, before, None) if BB else None, idx,
                                        part(BBD, before, None) if BBD is not None else None, alphas),
                        "oos": summarize(part(X, after, None), kr, krr, cfg, srng, part(BB, after, None) if BB else None, idx,
                                         part(BBD, after, None) if BBD is not None else None, alphas)}
            res = {"strategy": name, "label": S[name]["label"], "params": prm, "group": g,
                   "cost": three(T, "ret", "r", B, BD), "cost0": three(T0, "ret0", "r0", None, None),
                   "b0": summarize(B, "ret", "r", cfg, srng), "b0d": summarize(BD, "ret", "r", cfg, srng)}
            res["status"] = status_of(res["cost"]["oos"], cfg)
            res["status_bonf"] = status_of(res["cost"]["oos"], cfg, "vs_b0d_ci_bonf")
            if name == "S1":
                res["rule"] = s1_rule
            results.append(res)

    lv = defaultdict(int)
    for e in ev_ok:
        lv[e["cons"]["level"]] += 1
    out = {"version": cfg["version"] + ("" if s1_rule == "r1" else "-S1r0"), "registered": cfg["registered"], "fixes": cfg.get("_fixes", []),
           "generated_at": (now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))).isoformat(timespec="seconds"),
           "period": [dates_sorted[0], dates_sorted[-1]] if dates_sorted else None, "split_cut": cut,
           "grid_size": len(grid), "groups": cfg["groups"], "n_tests": n_tests, "alpha_bonf": round(alphas[1], 5),
           "events": len(events), "events_with_prices": len(ev_ok), "coverage": coverage, "tpex_ok": tpex_ok, "twse_ok": twse_ok,
           "adjusted_stocks": sum(1 for b in bars.values() if b.adjusted), "stocks_with_prices": len(bars),
           "level_counts": {str(k): v for k, v in sorted(lv.items())},
           "fund_known": sum(e["cons"]["fund"] is not None for e in ev_ok),
           "intl_known": sum(e["cons"]["intl"] is not None for e in ev_ok),
           "notes": ["只描述歷史統計,不構成買賣建議",
                     "判定看相對「同日、同題材籃子隨機股」(B0d)的超額報酬 CI;絕對報酬另列,會受大盤漲跌主導",
                     "主結果 = 實際成本、後段樣本(依訊號日前 70% / 後 30% 切分);後段樣本數或訊號日 < 30 → 樣本不足",
                     f"共 {n_tests} 列,每列單獨看約有 5% 機率碰巧顯示超額為正或較差;另列 Bonferroni 校正(α = {round(alphas[1], 4)})的判定",
                     "成本:手續費 × 折扣 + 證交稅 + 滑價,費率需核對現行規定",
                     "有還原係數的股票用還原價,其餘未還原;漲停開盤、一字跌停鎖死、20 日均成交值 < 2,000 萬已處理;處置股未排除(沒有資料)",
                     "國際端與來源組成從 2026-11-30 起才開始每日存檔,之前的事件國際票記為不明"] +
                    ([] if tpex_ok else ["上櫃資料不足(有價格的上櫃事件 < 80%)"]) +
                    ([] if twse_ok else ["上市資料不足(有價格的上市事件 < 80%),缺的日 K 下次執行會補抓"]),
           "results": results}
    os.makedirs(os.path.join(base, "backtest_out"), exist_ok=True)
    with open(os.path.join(base, out_path), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


def print_summary(o):
    print(f"[csbt] {o['version']} 期間 {o['period']} 切分 {o['split_cut']} 事件 {o['events']}(有價格 {o['events_with_prices']})"
          f" 覆蓋 {json.dumps(o['coverage'], ensure_ascii=False)} 還原 {o['adjusted_stocks']}/{o['stocks_with_prices']}"
          f" 等級 {o['level_counts']} 資金已知 {o['fund_known']} 國際已知 {o['intl_known']} 檢定 {o['n_tests']}")
    for r in o["results"]:
        a, s = r["cost"]["all"], r["cost"]["oos"]
        print(f"  {r['strategy']} {json.dumps(r['params'])} {r['group']:4s} | 全部 n={a.get('n')} E={a.get('E_pct')} vsB0d={a.get('vs_b0d_pct')} CI={a.get('vs_b0d_ci')}"
              f" 出場={a.get('exits')} | 後段 n={s.get('n')} 日={s.get('dates')} 勝率={s.get('win')} E={s.get('E_pct')}% vsB0d={s.get('vs_b0d_pct')}"
              f" CI={s.get('vs_b0d_ci')} → {r['status']} / Bonf {r['status_bonf']}")


if __name__ == "__main__":
    print_summary(run())
    # r1 [F1]:第一版 S1 規則(與出場條件矛盾)另存,供對照,不進頁面判定
    r0 = run(s1_rule="r0", out_path=os.path.join("backtest_out", "consensus_bt_r0.json"), only={"S1"})
    print(f"[csbt] r0 對照另存 backtest_out/consensus_bt_r0.json({len(r0['results'])} 列)")
    sys.exit(0)
