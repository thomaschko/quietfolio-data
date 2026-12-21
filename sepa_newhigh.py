# -*- coding: utf-8 -*-
"""創新高動能突破(SEPA / VCP)篩選 —— v2026-12-20-sepa(使用者 2026-12-20 規格,核准實作)

輸入:ohlc_full/(全市場日 K,ohlc_full.py)、adj_factors.json(還原權值)、theme_page/cache/_TAIEX.json(加權指數)、
      af_data/is.csv.gz(單季 EPS / 營收 / 毛利)、af_data/company.csv.gz(產業)、theme_page/*.json(趨勢題材成分股)。
輸出 newhigh_sepa.json:今日符合條件的個股、創新高族群(產業 / 趨勢題材)、金流(成交值占比、法人買賣超)。
所有門檻在 CFG(規格參數化);型態(VCP)為近似規則判斷,需人工確認。只描述,不構成買賣建議。
"""
import bisect
import csv
import datetime as dt
import gzip
import json
import math
import os
import statistics as S
import sys

import ohlc_full as OF

VERSION = "v2026-12-20-sepa"
OUT = "newhigh_sepa.json"
CFG = {
    # §1 趨勢與創新高
    "sma_fast": 50, "sma_slow": 200, "sma_slow_rising_days": 20,
    "hi_window": 252, "near_high_pct": 5.0,
    "rs_weights": [[63, 0.4], [126, 0.2], [189, 0.2], [252, 0.2]], "rs_min": 70,
    # §2 VCP 底部
    "base_min_days": 15, "base_max_days": 300, "vcp_segments": 3, "vcp_last_depth_max": 12.0,
    "vol_dryup_ratio": 0.8, "vol_dryup_days": 10,
    # §3 基本面
    "eps_yoy_min": 20.0, "eps_yoy_strong": 30.0,
    "report_lag_days": {"03-31": 45, "06-30": 45, "09-30": 45, "12-31": 90},
    # §4 進場
    "breakout_vol_mult": 1.5, "vol_avg_days": 50, "max_extended_pct": 5.0, "hold_days": 3,
    # §6 風控(只顯示參考價,不下單)
    "stop_pct": [5.0, 8.0], "staggered_stop": [[4.0, 0.5], [8.0, 0.5]], "breakeven_r": 2.0,
    # 流動性
    "min_value_20d": 2e7, "min_days_ipo": 20,
    "insti_days": 5, "value_avg_days": 20,
    "max_stocks_out": 150,
}
GROUP_MIN = 5
INDUSTRY = {"01": "水泥", "02": "食品", "03": "塑膠", "04": "紡織纖維", "05": "電機機械", "06": "電器電纜", "08": "玻璃陶瓷",
            "09": "造紙", "10": "鋼鐵", "11": "橡膠", "12": "汽車", "14": "建材營造", "15": "航運", "16": "觀光餐旅",
            "17": "金融保險", "18": "貿易百貨", "19": "綜合", "20": "其他", "21": "化學", "22": "生技醫療", "23": "油電燃氣",
            "24": "半導體", "25": "電腦及週邊", "26": "光電", "27": "通信網路", "28": "電子零組件", "29": "電子通路",
            "30": "資訊服務", "31": "其他電子", "32": "文化創意", "33": "農業科技", "34": "電子商務", "35": "綠能環保",
            "36": "數位雲端", "37": "運動休閒", "38": "居家生活", "91": "存託憑證"}


def _read(p, d=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return d


def _gz_csv(p):
    if not os.path.exists(p):
        return []
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ------------------------------------------------------------------ 資料
def load_adj(base):
    d = (_read(os.path.join(base, "adj_factors.json"), {}) or {}).get("stocks") or {}
    return {c: [(a.replace("-", ""), f) for a, f in seg] for c, seg in d.items()}


def load_adj_kept(base):
    """adj_factors.json 的 kept:這次沒抓到、沿用上次成功係數的股票(代號 → 上次成功日)"""
    return (_read(os.path.join(base, "adj_factors.json"), {}) or {}).get("kept") or {}


def adjust(rows, seg):
    """rows: [(d, o, h, l, c, vol, val)] → 價格欄 × 係數(成交量不動)"""
    if not seg:
        return rows
    out, j = [], 0
    for r in rows:
        while j + 1 < len(seg) and seg[j + 1][0] <= r[0]:
            j += 1
        f = seg[j][1]
        out.append((r[0], r[1] * f, r[2] * f, r[3] * f, r[4] * f, r[5], r[6]))
    return out


def load_taiex(base):
    """加權指數收盤:ohlc_full/taiex.csv(MI_INDEX 同一份回應,審查 F4)為主,缺的用 theme_page 快取補"""
    px = (_read(os.path.join(base, "theme_page", "cache", "_TAIEX.json"), {}) or {}).get("px") or []
    out = {d.replace("-", ""): v for d, v in px if v}
    out.update(OF.load_taiex(base))
    return out


def load_fund(base):
    """→ {code: [(avail_date, qend, eps, rev, gp)]}(單季;可用日 = 季底 + 公告期限)"""
    by = {}
    for r in _gz_csv(os.path.join(base, "af_data", "is.csv.gz")):
        if r["type"] not in ("EPS", "Revenue", "GrossProfit"):
            continue
        try:
            v = float(r["value"])
        except ValueError:
            continue
        by.setdefault(r["code"], {}).setdefault(r["date"], {})[r["type"]] = v
    out = {}
    for c, qs in by.items():
        rows = []
        for q, v in sorted(qs.items()):
            lag = CFG["report_lag_days"].get(q[5:], 45)
            avail = (dt.date.fromisoformat(q) + dt.timedelta(days=lag)).strftime("%Y%m%d")
            rows.append((avail, q, v.get("EPS"), v.get("Revenue"), v.get("GrossProfit")))
        out[c] = rows
    return out


def load_industry(base):
    out = {}
    for r in _gz_csv(os.path.join(base, "af_data", "company.csv.gz")):
        out[r["code"]] = INDUSTRY.get(r.get("industry_code") or "", "其他")
    return out


def load_listed(base):
    """上市(櫃)日 → {code: YYYYMMDD}(company.csv 的 listed)"""
    out = {}
    for r in _gz_csv(os.path.join(base, "af_data", "company.csv.gz")):
        if r.get("listed"):
            out[r["code"]] = r["listed"].replace("-", "")[:8]
    return out


def load_themes(base):
    idx = _read(os.path.join(base, "theme_page", "index.json"), {}) or {}
    out = {}
    for t in idx.get("themes") or []:
        d = _read(os.path.join(base, "theme_page", t["id"] + ".json"), {}) or {}
        for s in d.get("stocks") or []:
            out.setdefault(s["code"], []).append(t["name"])
    return out


def load_names(base):
    """名稱:ohlc_full/names.json(抓日 K 時記下),缺的用趨勢題材 / 族群金流的名稱補"""
    names = {}
    for t in ((_read(os.path.join(base, "theme_page", "index.json"), {}) or {}).get("themes") or []):
        for s in (_read(os.path.join(base, "theme_page", t["id"] + ".json"), {}) or {}).get("stocks") or []:
            if s.get("name"):
                names[s["code"]] = s["name"]
    gf = _read(os.path.join(base, "intl_names.json"), {}) or {}
    names.update(gf.get("tw") or {})
    names.update(_read(os.path.join(base, OF.OUT, "names.json"), {}) or {})
    return names


# ------------------------------------------------------------------ 指標
def sma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def fund_metrics(rows, asof):
    """最近一季(asof 時已公告)EPS 年增、前幾季、加速、營收年增、毛利率變化"""
    have = [r for r in rows if r[0] <= asof]
    if not have:
        return None
    byq = {r[1]: r for r in have}

    def yoy(q, i):
        prev = byq.get(str(int(q[:4]) - 1) + q[4:])
        cur = byq.get(q)
        if not prev or not cur or cur[i] is None or prev[i] is None:
            return None
        if prev[i] <= 0:
            return None if cur[i] <= 0 else 999.0          # 由虧轉盈 → 999(顯示「轉盈」)
        return round((cur[i] / prev[i] - 1) * 100, 1)
    qs = [r[1] for r in have][-4:]
    eps = [yoy(q, 2) for q in qs]
    last = have[-1]
    gm = (last[4] / last[3] * 100) if last[3] and last[4] is not None else None
    p = byq.get(str(int(last[1][:4]) - 1) + last[1][4:])
    gm_prev = (p[4] / p[3] * 100) if p and p[3] and p[4] is not None else None
    e = [x for x in eps if x is not None]
    return {"q": last[1], "eps": last[2], "eps_yoy": eps[-1], "eps_yoy_hist": eps,
            "eps_streak": next((i for i, x in enumerate(reversed(eps)) if x is None or x < CFG["eps_yoy_min"]), len(eps)),
            "eps_accel": len(e) >= 2 and eps[-1] is not None and eps[-2] is not None and eps[-1] > eps[-2],
            "rev_yoy": yoy(last[1], 3), "gm": round(gm, 1) if gm is not None else None,
            "gm_chg": round(gm - gm_prev, 1) if gm is not None and gm_prev is not None else None}


def base_vcp(rows, cfg=CFG):
    """近似 VCP:底部 = 近 base_max_days 天(不含今天)最高點到昨天;分 vcp_segments 段算每段回檔深度,
    深度遞減且最後一段 ≤ vcp_last_depth_max% → 收縮;近 vol_dryup_days 天均量 ÷ 底部均量 ≤ vol_dryup_ratio → 量縮"""
    hist = rows[:-1][-cfg["base_max_days"]:]
    if len(hist) < cfg["base_min_days"]:
        return None
    hi = [r[2] for r in hist]
    p = max(range(len(hi)), key=lambda i: (hi[i], -i))          # 底部左側高點(同高取最早)
    blen = len(hist) - p
    if blen < cfg["base_min_days"]:
        return {"base_days": blen, "pivot": round(hist[p][2], 2), "in_base": False}
    seg = hist[p:]
    k = cfg["vcp_segments"]
    n = len(seg) // k
    depths = []
    for i in range(k):
        part = seg[i * n:(i + 1) * n] if i < k - 1 else seg[i * n:]
        h, l = max(r[2] for r in part), min(r[3] for r in part)
        depths.append(round((h - l) / h * 100, 1) if h else None)
    contract = all(depths[i] is not None and depths[i + 1] is not None and depths[i + 1] < depths[i] for i in range(k - 1)) \
        and depths[-1] is not None and depths[-1] <= cfg["vcp_last_depth_max"]
    v_base = sum(r[5] for r in seg) / len(seg)
    v_last = sum(r[5] for r in seg[-cfg["vol_dryup_days"]:]) / min(len(seg), cfg["vol_dryup_days"])
    dry = v_base > 0 and v_last / v_base <= cfg["vol_dryup_ratio"]
    return {"base_days": blen, "base_weeks": round(blen / 5, 1), "pivot": round(hist[p][2], 2),
            "pivot_date": hist[p][0], "depths": depths, "contracting": contract,
            "vol_dry": dry, "vol_ratio": round(v_last / v_base, 2) if v_base else None, "in_base": True}


def stock_eval(code, rows, taiex, fund, cfg=CFG, listed=None):
    """rows = 還原後日 K(依日期)。listed = 上市日 YYYYMMDD(company.csv)。→ dict(最新一天)或 None(資料不足 / 流動性不足)"""
    if len(rows) < cfg["min_days_ipo"]:
        return None
    c = [r[4] for r in rows]
    v = [r[5] for r in rows]
    val20 = sum(r[6] for r in rows[-20:]) / min(20, len(rows))
    if val20 < cfg["min_value_20d"]:
        return None
    d = rows[-1][0]
    close = c[-1]
    s50, s200 = sma(c, cfg["sma_fast"]), sma(c, cfg["sma_slow"])
    s200_prev = sma(c[:-cfg["sma_slow_rising_days"]], cfg["sma_slow"]) if len(c) > cfg["sma_slow"] + cfg["sma_slow_rising_days"] else None
    w = rows[-cfg["hi_window"]:]
    hi52 = max(r[2] for r in w)
    hi_all = max(r[2] for r in rows)
    lo52 = min(r[3] for r in w)
    # 2026-12-20 審查 F2:新上市 = 上市日在一年內(company.csv),不是「資料天數不足」(回補期間每檔資料都不足一年)
    ipo = bool(listed and (dt.datetime.strptime(d, "%Y%m%d") - dt.datetime.strptime(listed, "%Y%m%d")).days < 365)
    win_days = min(cfg["hi_window"], len(rows))
    above = close > s50 if s50 else None
    above200 = close > s200 if s200 else None
    rising = s200 > s200_prev if s200 and s200_prev else None
    if s200 is None:
        stage = "歷史不足"
    elif above and above200 and rising:
        stage = "第二階段"
    elif not above200 and rising is False:
        stage = "第四階段"
    elif not above200:
        stage = "第一 / 三階段"
    else:
        stage = "整理"
    from_hi = round((close / hi52 - 1) * 100, 2)
    new_hi = rows[-1][2] >= hi52 - 1e-9
    near = from_hi >= -cfg["near_high_pct"]
    rng_pos = round((close - lo52) / (hi52 - lo52), 3) if hi52 > lo52 else None
    # RS:加權報酬(之後全市場排名);RS 線 = 收盤 ÷ 加權指數
    rs_raw, wsum = 0.0, 0.0
    for n, wt in cfg["rs_weights"]:
        if len(c) > n:
            rs_raw += wt * (c[-1] / c[-1 - n] - 1)
            wsum += wt
    rs_raw = rs_raw / wsum if wsum else None
    rsl = [(r[0], r[4] / taiex[r[0]]) for r in rows[-cfg["hi_window"]:] if taiex.get(r[0])]
    rsl_hi = bool(rsl) and rsl[-1][1] >= max(x for _, x in rsl) - 1e-12
    va = sma(v[:-1], min(cfg["vol_avg_days"], len(v) - 1)) if len(v) >= 2 else None   # 審查 F13:均量不含當天
    vol_mult = round(v[-1] / va, 2) if va else None
    b = base_vcp(rows, cfg)
    piv = b["pivot"] if b else None
    breakout = bool(b and b.get("in_base") and close > piv and c[-2] <= piv)
    ext = round((close / piv - 1) * 100, 2) if piv else None
    f = fund_metrics(fund, d) if fund else None
    checks = {
        "stage2": stage == "第二階段",
        "new_high": bool(new_hi) or (not ipo and rows[-1][2] >= hi_all - 1e-9),
        "near_high": near,
        "vcp": bool(b and b.get("contracting")),
        "vol_dry": bool(b and b.get("vol_dry")),
        "eps": bool(f and f["eps_yoy"] is not None and f["eps_yoy"] >= cfg["eps_yoy_min"]),
        "breakout": breakout and (vol_mult or 0) >= cfg["breakout_vol_mult"] and (ext or 0) <= cfg["max_extended_pct"],
    }
    stops = [round(close * (1 - p / 100), 2) for p in cfg["stop_pct"]]
    return {"code": code, "date": d, "close": round(close, 2), "sma50": round(s50, 2) if s50 else None,
            "sma200": round(s200, 2) if s200 else None, "sma200_rising": rising, "stage": stage, "ipo": ipo,
            "hi_window_days": win_days,
            "hi52": round(hi52, 2), "from_hi_pct": from_hi, "range_pos": rng_pos, "new_high_52w": bool(new_hi),
            "high_all_avail": rows[-1][2] >= hi_all - 1e-9, "rs_raw": rs_raw, "rs_line_high": rsl_hi,
            "vol_mult": vol_mult, "value": rows[-1][6], "value20": val20, "base": b, "pivot": piv,
            "extended_pct": ext, "fund": f, "checks": checks, "stop_ref": stops,
            "ret20": round((c[-1] / c[-21] - 1) * 100, 2) if len(c) > 20 else None}


def rank_pct(vals):
    s = sorted(x for x in vals if x is not None)
    return lambda x: None if x is None or not s else max(1, min(99, round(bisect.bisect_right(s, x) / len(s) * 99)))


def market_regime(taiex):
    ds = sorted(taiex)
    v = [taiex[d] for d in ds]
    s50, s200 = sma(v, 50), sma(v, 200)
    if not s200:
        return {"label": "資料不足"}
    lab = "多頭" if v[-1] > s50 and v[-1] > s200 else "空頭" if v[-1] < s50 and v[-1] < s200 else "震盪"
    return {"date": ds[-1], "close": v[-1], "sma50": round(s50, 1), "sma200": round(s200, 1), "label": lab,
            "note": "規格 §5:空頭 / 震盪時縮減部位或試單;「上漲加速日」未自動判定"}


def _adj_check(data, adj, asof, names=None, listed=None, kept=None):
    """還原缺口檢查(只描述,不插補;2026-12-21 改版)
    漲跌幅限制 ±10%,所以「還原後」單日收盤變動超過 ±10.5% 只可能是除權息 / 減資 / 面額變更沒還原到,或資料錯誤
    (上市 / 上櫃頭 5 個交易日沒有漲跌幅限制,排除)。原本「跌 > 9% 且隔天沒回升」會把真的跌停(例如 2025-04 關稅急跌)也算進去。"""
    names, listed, kept = names or {}, listed or {}, kept or {}
    cal = sorted({r[0] for s in data.values() for r in s["rows"]})
    pos = {d: i for i, d in enumerate(cal)}
    beyond, ld_only = [], 0
    for code, s in data.items():
        rows = adjust(s["rows"], adj.get(code))
        ls = listed.get(code)
        skip = 0
        if ls and rows and rows[0][0] <= ls:
            skip = sum(1 for r in rows if r[0] < ls) + 5
        hit, ld = False, False
        for i in range(max(1, skip), len(rows)):
            p, x = rows[i - 1][4], rows[i][4]
            if not p or not x:
                continue
            ch = x / p - 1
            halt = pos.get(rows[i][0], 0) - pos.get(rows[i - 1][0], 0) - 1     # 中間沒交易的天數(停牌,常見於減資換發)
            if abs(ch) > 0.105:
                beyond.append([code, names.get(code, ""), rows[i][0], round(ch * 100, 1), code in adj, halt])
                hit = True
            elif ch < -0.09:
                ld = True
        if code not in adj and ld and not hit:
            ld_only += 1
    beyond.sort(key=lambda r: r[2], reverse=True)
    return {"no_factor": sum(1 for c in data if c not in adj), "kept": len(kept),
            "beyond_limit_stocks": len({r[0] for r in beyond}), "beyond_limit": beyond[:40],
            "limit_down_only": ld_only,
            "fields": ["代號", "名稱", "日期", "漲跌%", "有還原係數", "前面停牌天數"],
            "note": "超過 ±10.5% 的單日跳動(已套用還原係數後)= 需要確認;前面有停牌的多半是減資或面額變更後恢復交易:可能是減資、面額變更或除權息沒還原到;"
                    "沒有還原係數、只有 −9% ~ −10% 跌幅的多半是真的跌停。沒有係數的股票,一般現金股利(多半 < 9%)的缺口這裡抓不到。只描述,不插補"}


def _bt_summary(base):
    b = _read(os.path.join(base, "backtest_out", "sepa_bt.json"), None)
    if not b:
        return None
    return {k: b.get(k) for k in ("version", "generated_at", "status", "period", "n_signals", "n_unfilled_limit_up", "main", "all", "oos",
                                   "baseline_all", "staggered", "avg_hold", "groups", "prereg")}


# ------------------------------------------------------------------ 主流程
def run(base=".", now=None):
    print(f"[sepa] {VERSION}")
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    since = (now - dt.timedelta(days=760)).strftime("%Y%m%d")
    data = OF.load_ohlc(base, since)
    st = _read(os.path.join(base, OF.STATE), {}) or {}
    full_days = sorted(d for d, r in (st.get("days") or {}).items() if r.get("twse") and r.get("tpex"))
    limits = []
    if len(full_days) < 252:
        limits.append(f"全市場日 K 只有 {len(full_days)} 天(需 ≥ 252 天):200 日均線、52 週新高、RS 可能不完整,回補中")
    asof = full_days[-1] if full_days else None
    adj, taiex, fund = load_adj(base), load_taiex(base), load_fund(base)
    ind, themes, names, listed = load_industry(base), load_themes(base), load_names(base), load_listed(base)
    insti = OF.load_insti(base, ((dt.datetime.strptime(asof, "%Y%m%d") if asof else now) - dt.timedelta(days=40)).strftime("%Y%m%d"))
    rows_all, out = {}, []
    mkt_value = {}
    for code, s in data.items():
        rows = [r for r in s["rows"] if r[0] <= (asof or "99999999")]
        if not rows or rows[-1][0] != asof:
            continue
        for r in rows[-CFG["value_avg_days"] - 1:]:
            mkt_value[r[0]] = mkt_value.get(r[0], 0) + r[6]
        rows = adjust(rows, adj.get(code))
        e = stock_eval(code, rows, taiex, fund.get(code), listed=listed.get(code))
        if e:
            e["mkt"] = s["mkt"]
            rows_all[code] = rows
            out.append(e)
    adj_check = _adj_check(data, adj, asof, names, listed, load_adj_kept(base))
    rk = rank_pct([e["rs_raw"] for e in out])
    for e in out:
        e["rs"] = rk(e["rs_raw"])
        e["checks"]["rs"] = (e["rs"] or 0) >= CFG["rs_min"]
        e["name"] = names.get(e["code"], "")
        e["industry"] = ind.get(e["code"], "其他")
        e["themes"] = themes.get(e["code"], [])
        # 金流:成交值占全市場、對 20 日平均;法人近 5 日買賣超(外資 + 投信,金額 ≈ 股數 × 收盤)
        tot = mkt_value.get(e["date"])
        hist = [(r[6], mkt_value.get(r[0])) for r in rows_all[e["code"]][-CFG["value_avg_days"] - 1:-1]]
        sh = [a / b for a, b in hist if b]
        e["value_share_pct"] = round(e["value"] / tot * 100, 3) if tot else None
        e["value_share_vs20"] = round((e["value"] / tot) / (sum(sh) / len(sh)), 2) if tot and sh and sum(sh) else None
        ins = (insti.get(e["code"]) or [])[-CFG["insti_days"]:]
        e["insti_5d_yi"] = round(sum((x[1] + x[2]) for x in ins) * e["close"] / 1e8, 2) if ins else None
        e["insti_days"] = len(ins)
        e["score"] = sum(1 for k in ("stage2", "near_high", "rs", "vcp", "vol_dry", "eps") if e["checks"].get(k))
        e.pop("rs_raw", None)
    # 個股:創新高或接近新高 + 第二階段(或 IPO);排序:突破 > 條件數 > RS
    cand = [e for e in out if e["checks"]["near_high"] and (e["checks"]["stage2"] or e["ipo"])]
    # 審查 F8:中性排序(只依 RS);條件數只顯示、不排序
    cand.sort(key=lambda e: (-(e["rs"] or 0), e["code"]))
    # 族群
    groups = {"industry": {}, "theme": {}}
    for e in out:
        keys = [("industry", e["industry"])] + [("theme", t) for t in e["themes"]]
        for kind, k in keys:
            g = groups[kind].setdefault(k, {"name": k, "n": 0, "n_new_high": 0, "n_near": 0, "n_stage2": 0,
                                             "rs": [], "ret20": [], "value": 0.0, "value_share": [], "insti": 0.0,
                                             "codes_new_high": []})
            g["n"] += 1
            g["n_new_high"] += int(e["new_high_52w"])
            g["n_near"] += int(e["checks"]["near_high"])
            g["n_stage2"] += int(e["checks"]["stage2"])
            if e["rs"] is not None:
                g["rs"].append(e["rs"])
            if e["ret20"] is not None:
                g["ret20"].append(e["ret20"])
            g["value"] += e["value"]
            if e["value_share_vs20"]:
                g["value_share"].append(e["value_share_vs20"])
            g["insti"] += e["insti_5d_yi"] or 0
            if e["new_high_52w"]:
                g["codes_new_high"].append([e["code"], e["name"]])
    tot = mkt_value.get(asof) or 0
    gout = {}
    for kind, gs in groups.items():
        rows = []
        for g in gs.values():
            if g["n"] < GROUP_MIN:
                continue
            rows.append({"name": g["name"], "n": g["n"], "n_new_high": g["n_new_high"], "n_near": g["n_near"],
                         "n_stage2": g["n_stage2"], "pct_near": round(g["n_near"] / g["n"] * 100, 1),
                         "rs_median": S.median(g["rs"]) if g["rs"] else None,
                         "ret20_median": round(S.median(g["ret20"]), 2) if g["ret20"] else None,
                         "value_share_pct": round(g["value"] / tot * 100, 2) if tot else None,
                         "value_vs20_median": round(S.median(g["value_share"]), 2) if g["value_share"] else None,
                         "insti_5d_yi": round(g["insti"], 1), "new_high": g["codes_new_high"][:12]})
        rows.sort(key=lambda x: (-x["pct_near"], -x["n_near"]))          # 審查 F9:依接近新高比例(避免大產業只因檔數多排前面)
        gout[kind] = rows[:40]
    keep = ("code", "name", "mkt", "industry", "themes", "close", "from_hi_pct", "new_high_52w", "high_all_avail", "stage", "hi_window_days",
            "ipo", "rs", "rs_line_high", "sma50", "sma200", "vol_mult", "pivot", "extended_pct", "base", "fund", "checks",
            "score", "stop_ref", "ret20", "value_share_pct", "value_share_vs20", "insti_5d_yi", "range_pos")
    flow = sorted([e for e in cand if e["value_share_vs20"]], key=lambda e: -(e["value_share_vs20"] or 0))[:30]
    res = {"version": VERSION, "generated_at": now.isoformat(timespec="seconds"), "asof": asof,
           "days_available": len(full_days), "universe": len(out), "market": market_regime(taiex),
           "counts": {"new_high_52w": sum(e["new_high_52w"] for e in out), "near_high": sum(e["checks"]["near_high"] for e in out),
                      "stage2": sum(e["checks"]["stage2"] for e in out), "breakout": sum(e["checks"]["breakout"] for e in out),
                      "candidates": len(cand)},
           "cfg": CFG, "stocks": [{k: e.get(k) for k in keep} for e in cand[:CFG["max_stocks_out"]]],
           "groups": gout, "flow": [{k: e.get(k) for k in ("code", "name", "industry", "value_share_pct", "value_share_vs20",
                                                          "insti_5d_yi", "from_hi_pct", "rs", "checks")} for e in flow],
           "backtest": _bt_summary(base), "adj_check": adj_check,
           "hi_window_days": min(CFG["hi_window"], len(full_days)),
           "sort_note": "依 RS 由高到低;條件數只顯示,未經驗證,不代表排序先後的意義",
           "data_limitation": limits,
           "notes": ["規則依使用者 2026-12-20 規格參數化;VCP、底部為近似規則判斷,需人工看圖確認",
                     "「歷史新高」只能看到已回補的資料期間(約兩年),標為「資料期間新高」",
                     "EPS 用單季財報,可用日 = 季底 + 45 天(第 4 季 90 天)",
                     "停損參考價 = 收盤 × (1 − 5% / 8%);只描述,不構成買賣建議"]}
    with open(os.path.join(base, OUT), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, separators=(",", ":"))
    return res


if __name__ == "__main__":
    r = run()
    print(f"[sepa] 資料日 {r['asof']}、可用 {r['days_available']} 天、宇宙 {r['universe']} 檔;{r['counts']};大盤 {r['market'].get('label')}")
    for e in r["stocks"][:15]:
        print("  ", e["code"], e["name"], e["stage"], "距高", e["from_hi_pct"], "RS", e["rs"], "條件", e["score"],
              "突破" if e["checks"]["breakout"] else "", (e["fund"] or {}).get("eps_yoy"))
    for k in ("industry", "theme"):
        print("  族群", k, [(g["name"], g["n_new_high"], g["n"]) for g in r["groups"][k][:8]])
    print("  資料限制:", r["data_limitation"])
    sys.exit(0)
