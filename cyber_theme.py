# -*- coding: utf-8 -*-
"""發酵雷達「資安」題材分組關鍵詞模組 v2026-12-02-cyber(規格:使用者 2026-12-02 cybersecurity_radar_spec.md)

文章來源(2026-12-02 與使用者確認):
- 鉅亨搜尋只搜少數主幹詞(ANCHORS;標題 + 摘要可做同句比對),可指定日期 → 第一次執行回補 BACKFILL_DAYS 天當基準
- src4 的 23 源今日標題(news_sources.fetch_titles_by_source):只計入「今日提及 / 熱門詞 / 個股」,**不計入暴增比與 z**
  (沒有歷史,混入會讓今天相對基準虛胖——與 src1 不混 23 源的理由相同)
計分(theme_groups.py):單篇單組 = group.weight × w;日分數依該組半衰期累積;暴增比 / z 對前 20 天;G09 不計入總分。
輸出 cyber_theme.json;每日分數存 theme_groups_history/cybersecurity.json。只描述,不構成買賣建議;權重未經驗證。
"""
import datetime as dt
import glob
import json
import os
import re
import sys
import time

import theme_groups as TG

VERSION = TG.VERSION
CFG_PATH = os.path.join("config", "themes", "cybersecurity.json")
HIST_PATH = os.path.join("theme_groups_history", "cybersecurity.json")
OUT = "cyber_theme.json"
TPE = dt.timezone(dt.timedelta(hours=8))
ANCHORS = ["資安", "PQC", "後量子", "勒索軟體", "駭客", "資料外洩", "零信任", "OT資安"]
BACKFILL_DAYS = 25
REFETCH_DAYS = 3          # 每次重抓最近幾天(補排程延誤、鉅亨晚收錄)
BASELINE_DAYS = 20
RECENT_STOCK_DAYS = 3
ROTATION_AI_DROP = -2.0
ROTATION_MULT = 2.0
EXCLUDE_TOTAL = {"G09_si_rotation"}
KIND = {"short": "事件", "medium": "中期", "long": "結構"}


def _load(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ------------------------------------------------------------------ 代號驗證
def verify_stocks(cfg, name2code, code2name):
    """回 (stocks_ok, table)。代號與官方簡稱對不上 → 用名稱查;code=null → 用名稱查;查不到 → 剔除"""
    def norm(n):
        return re.sub(r"[\s*]|-KY$|股份有限公司$", "", n or "")

    def find(name):
        for n in (name, norm(name), re.sub(r"(科技|資訊|電通|服務)$", "", norm(name))):
            if n and n in name2code:
                return name2code[n]
        return None
    ok, table = [], []
    for s in cfg.get("stocks", []):
        code, name = s.get("code"), s["name"]
        off = code2name.get(code) if code else None
        if code and off and (norm(off) in norm(name) or norm(name).startswith(norm(off)) or norm(off).startswith(norm(name)[:2])):
            res = "符合" + ("(原標未驗證,已確認)" if not s.get("code_verified") else "")
            ok.append(dict(s, code_verified=True, official_name=off))
        else:
            got = find(name)
            if got:
                res = f"代號更正 {code}→{got}" if code else f"補上代號 {got}"
                ok.append(dict(s, code=got, code_verified=True, official_name=code2name.get(got)))
                code = got
            else:
                res = "查無上市櫃代號,剔除" + (f"(原代號 {code} 官方名 {off})" if code else "")
        table.append({"code": code, "name": name, "official": code2name.get(code) if code else None, "result": res})
    return ok, table


def company_name_index(code2name):
    """受害者偵測用的公司名:官方簡稱(≥2 字);金控「XX金」另加「XX銀行 / XX銀 / XX金控」"""
    idx = {}
    for c, n in code2name.items():
        if not re.fullmatch(r"[1-9]\d{3}", c or ""):
            continue
        n = re.sub(r"\*|-KY$", "", n or "")
        if len(n) < 2:
            continue
        names = [n]
        if n.endswith("金") and len(n) >= 3:
            b = n[:-1]
            names += [b + "銀行", b + "銀", b + "金控"]
        idx[c] = names
    return idx


# ------------------------------------------------------------------ 文章
def _clean(s):
    return re.sub(r"<[^>]+>|&nbsp;", " ", s or "").strip()


def fetch_cnyes(start_ts, search=None):
    """主幹詞搜尋 → [{"date","text","src"}],依標題去重"""
    if search is None:
        from event_theme_radar import cnyes_search as search
    seen, out = set(), []
    for kw in ANCHORS:
        try:
            items = search(kw, start_ts)
        except Exception as e:      # noqa: BLE001
            print(f"  ⚠ 鉅亨 {kw}: {e}")
            continue
        for it in items:
            t = _clean(it.get("title"))
            if not t or t in seen:
                continue
            seen.add(t)
            d = dt.datetime.fromtimestamp(it.get("publishAt") or 0, TPE).date().isoformat()
            out.append({"date": d, "text": t + "。" + _clean(it.get("summary")), "src": "cnyes"})
        time.sleep(0.3)
    return out


def fetch_src4(fetch=None):
    if fetch is None:
        from news_sources import fetch_titles_by_source as fetch
    by = fetch() or {}
    seen, out = set(), []
    for src, titles in by.items():
        for t in titles or []:
            t = _clean(t)
            if t and t not in seen:
                seen.add(t)
                out.append({"text": t, "src": src})
    return out


# ------------------------------------------------------------------ 價格
def price_series(base="."):
    days, px = [], {}
    for p in sorted(glob.glob(os.path.join(base, "price_history", "2*.json"))):
        d = os.path.basename(p)[:8]
        if not re.fullmatch(r"\d{8}", d):
            continue
        snap = _load(p, None)
        if not isinstance(snap, dict):
            continue
        days.append(d)
        for c, v in snap.items():
            if v and v[0]:
                px.setdefault(c, {})[d] = float(v[0])
    return days, px


def price_pos(code, days, px, n=40):
    s = [px.get(code, {}).get(d) for d in days[-n:]]
    s = [v for v in s if v]
    if len(s) < 20 or max(s) == min(s):
        return None
    pos = (s[-1] - min(s)) / (max(s) - min(s))
    return "🟢" if pos < 1 / 3 else "🔴" if pos > 2 / 3 else "🟡"


def ai_group_return(base, days, px):
    """既有 AI 族群定義 = 趨勢題材頁「AI 伺服器 / 網通」成分股,最近兩個交易日收盤的等權平均報酬(%)"""
    codes = [s["code"] for s in (_load(os.path.join(base, "theme_page", "ai_server.json"), {}).get("stocks") or [])]
    if len(days) < 2 or not codes:
        return None, None
    a, b = days[-2], days[-1]
    rs = [(px[c][b] / px[c][a] - 1) * 100 for c in codes if c in px and a in px[c] and b in px[c]]
    return (round(sum(rs) / len(rs), 2) if rs else None), b


def rotation_flag(ai_ret, g09_today, g09_hist):
    """AI 族群 ≤ -2% 且 G09 當日分數 ≥ 前 20 天平均 × 2 → 防禦性輪動(不是基本面題材升溫)"""
    vals = [v for v in g09_hist if v is not None]
    if ai_ret is None or len(vals) < BASELINE_DAYS:
        return False, "資料不足(AI 族群報酬或 G09 基準未滿 20 天)"
    mu = sum(vals) / len(vals)
    ok = ai_ret <= ROTATION_AI_DROP and g09_today > 0 and g09_today >= ROTATION_MULT * mu
    return ok, None


# ------------------------------------------------------------------ 主流程
def score_day(arts, cfg, m, cidx):
    raw, stocks, terms, victims, flags, ment = {}, {}, {}, [], [], set()
    for a in arts:
        r = TG.score_article(a["text"], cfg, m, cidx)
        for gid, g in r["groups"].items():
            raw[gid] = raw.get(gid, 0) + g["score"]
            terms.setdefault(gid, {})
            terms[gid][g["term"]] = terms[gid].get(g["term"], 0) + 1
        for code, gs in r["stock_hits"].items():
            for gid, v in gs.items():
                stocks.setdefault(code, {})
                stocks[code][gid] = round(stocks[code].get(gid, 0) + v, 4)
        for code in r["mentioned"]:
            if any(v > 0 for v in r["stock_hits"].get(code, {}).values()):
                stocks.setdefault(code, {})
                stocks[code]["_mention"] = round(stocks[code].get("_mention", 0) + 0.5, 4)
        ment |= r["mentioned"]
        victims += r["victims"]
        flags += r["flags"]
    return {"raw": {k: round(v, 4) for k, v in raw.items()}, "stocks": stocks, "terms": terms,
            "victims": victims, "flags": flags, "mentioned": sorted(ment), "n_articles": len(arts)}


def run(base=".", now=None, search=None, fetch4=None, names=None):
    print(f"[cyber] {VERSION}")
    now = now or dt.datetime.now(TPE)
    today = now.date()
    cfg = _load(os.path.join(base, CFG_PATH), None)
    limits = []
    # 1. 代號驗證
    if names is None:
        try:
            from event_theme_radar import build_name2code
            names = build_name2code()
        except Exception as e:      # noqa: BLE001
            names = ({}, {})
            limits.append(f"上市櫃名單取得失敗,代號未驗證、受害者偵測停用:{str(e)[:80]}")
    name2code, code2name = names
    if code2name:
        stocks_ok, vtable = verify_stocks(cfg, name2code, code2name)
    else:
        stocks_ok, vtable = [s for s in cfg["stocks"] if s.get("code")], []
    cfg = dict(cfg, stocks=stocks_ok)
    cidx = company_name_index(code2name)
    m = TG.Matcher()

    # 2. 歷史 + 鉅亨重抓 / 回補
    hist = _load(os.path.join(base, HIST_PATH), {"days": {}})
    days_have = sorted(hist["days"])
    start = (today - dt.timedelta(days=BACKFILL_DAYS if not days_have else REFETCH_DAYS))
    start_ts = int(dt.datetime.combine(start, dt.time(), TPE).timestamp())
    try:
        arts = fetch_cnyes(start_ts, search)
    except Exception as e:      # noqa: BLE001
        arts = []
        limits.append(f"鉅亨搜尋失敗:{str(e)[:80]}")
    if not arts:
        limits.append("鉅亨主幹詞搜尋沒有取得文章(今日分數可能偏低)")
    by_day = {}
    for a in arts:
        by_day.setdefault(a["date"], []).append(a)
    d = start
    while d <= today:
        k = d.isoformat()
        sd = score_day(by_day.get(k, []), cfg, m, cidx)
        old = hist["days"].get(k, {})
        hist["days"][k] = dict(old, cnyes=sd, updated=now.isoformat(timespec="seconds"))
        d += dt.timedelta(days=1)
    # 3. 23 源今日標題(只計入今日提及 / 熱門詞 / 個股)
    try:
        a4 = fetch_src4(fetch4)
    except Exception as e:      # noqa: BLE001
        a4 = []
        limits.append(f"23 源標題取得失敗:{str(e)[:80]}")
    hist["days"].setdefault(today.isoformat(), {})["src4"] = score_day(a4, cfg, m, cidx)
    os.makedirs(os.path.dirname(os.path.join(base, HIST_PATH)), exist_ok=True)
    json.dump(hist, open(os.path.join(base, HIST_PATH), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

    # 4. 半衰期累積(鉅亨分數,逐日曆天)+ 暴增比 / z
    first = min(dt.date.fromisoformat(k) for k in hist["days"])
    cal = [first + dt.timedelta(days=i) for i in range((today - first).days + 1)]
    gcfg = {g["id"]: g for g in cfg["groups"]}
    acc, series = {}, {gid: [] for gid in gcfg}
    raw_series = {gid: [] for gid in gcfg}
    for day in cal:
        raw = ((hist["days"].get(day.isoformat()) or {}).get("cnyes") or {}).get("raw") or {}
        for gid, g in gcfg.items():
            hl = cfg["windows"][g["window"]]["half_life_days"]
            acc[gid] = TG.accumulate(acc.get(gid), day - dt.timedelta(days=1) if gid in acc else None,
                                     raw.get(gid, 0.0), day, hl)
            series[gid].append(acc[gid])
            raw_series[gid].append(raw.get(gid, 0.0))
    total_series = [sum(series[g][i] for g in gcfg if g not in EXCLUDE_TOTAL) for i in range(len(cal))]
    tot_stat = TG.surge_stats(total_series[-1 - BASELINE_DAYS:-1], total_series[-1], BASELINE_DAYS)
    if tot_stat["insufficient"]:
        limits.append(f"基準只有 {tot_stat['baseline_days']} 天(需 {BASELINE_DAYS} 天),暴增比與 z 暫不計算")

    recent_keys = [(today - dt.timedelta(days=i)).isoformat() for i in range(RECENT_STOCK_DAYS)]
    groups = []
    for gid, g in gcfg.items():
        st = TG.surge_stats(series[gid][-1 - BASELINE_DAYS:-1], series[gid][-1], BASELINE_DAYS)
        tc = {}
        for k in recent_keys:
            dd = hist["days"].get(k) or {}
            for part in ("cnyes", "src4") if k == today.isoformat() else ("cnyes",):
                for t, n in ((dd.get(part) or {}).get("terms") or {}).get(gid, {}).items():
                    tc[t] = tc.get(t, 0) + n
        today_d = hist["days"].get(today.isoformat()) or {}
        groups.append({"id": gid, "name": g["name"], "window": g["window"], "kind": KIND[g["window"]],
                       "in_total": gid not in EXCLUDE_TOTAL,
                       "score": round(series[gid][-1], 3), "ratio": st["ratio"], "z": st["z"],
                       "today_raw": round(raw_series[gid][-1], 3),
                       "today_src4": round(((today_d.get("src4") or {}).get("raw") or {}).get(gid, 0.0), 3),
                       "top_terms": [t for t, _ in sorted(tc.items(), key=lambda x: -x[1])[:5]]})
    groups.sort(key=lambda x: -x["score"])

    # 5. G09 輪動
    days_px, px = price_series(base)
    ai_ret, ai_day = ai_group_return(base, days_px, px)
    g09 = "G09_si_rotation"
    rot, rot_note = rotation_flag(ai_ret, raw_series[g09][-1], raw_series[g09][-1 - BASELINE_DAYS:-1])
    if rot_note:
        limits.append("輪動訊號:" + rot_note)

    # 6. 受惠股 / 受害者 / 觀察名單
    victims, vcodes, flags, ment = [], set(), [], set()
    sc = {}
    for k in recent_keys:
        dd = hist["days"].get(k) or {}
        for part in ("cnyes", "src4"):
            p = dd.get(part) or {}
            for v in p.get("victims") or []:
                if v["code"] not in vcodes:
                    vcodes.add(v["code"])
                    victims.append({"code": v["code"], "name": v["name"], "trigger": v["trigger"], "date": k,
                                    "sentence": v.get("sentence")})
            flags += p.get("flags") or []
            ment |= set(p.get("mentioned") or [])
            for code, gs in (p.get("stocks") or {}).items():
                sc.setdefault(code, {})
                for gid, v in gs.items():
                    sc[code][gid] = round(sc[code].get(gid, 0) + v, 4)
    watch = {w["code"]: w for w in cfg.get("watch_negative_stocks", [])}
    byname = {s["code"]: s for s in stocks_ok}
    bens = []
    for code, gs in sc.items():
        if code in vcodes or code in watch or code not in byname:
            continue
        tot = round(sum(gs.values()), 2)
        if tot <= 0:
            continue
        bens.append({"code": code, "name": byname[code]["name"], "score": tot,
                     "groups": sorted(g for g, v in gs.items() if g != "_mention" and v > 0),
                     "mentioned": "_mention" in gs, "price_pos": price_pos(code, days_px, px)})
    bens.sort(key=lambda x: -x["score"])
    warnings = []
    for code, w in watch.items():
        hit = code in ment or any(any(n in (f.get("stocks") or []) for n in [w["name"]]) for f in flags)
        if hit:
            warnings.append({"code": code, "name": w["name"], "reason": w["reason"], "mark": "⚠️"})

    out = {"version": VERSION, "generated_at": now.isoformat(timespec="seconds"), "date": today.isoformat(),
           "config": CFG_PATH, "config_version": cfg.get("version"),
           "total": round(total_series[-1], 3), "surge_ratio": tot_stat["ratio"], "z": tot_stat["z"],
           "baseline_days": tot_stat["baseline_days"],
           "groups": groups, "rotation_flag": rot, "ai_group_return_pct": ai_ret, "ai_group_day": ai_day,
           "beneficiaries": bens[:15], "victims": victims, "watch_warnings": warnings,
           "penalties": flags[-10:],
           "sources": {"cnyes_articles": len(arts), "cnyes_anchors": ANCHORS, "src4_titles": len(a4)},
           "code_check": vtable, "data_limitation": limits,
           "notes": ["只描述新聞熱度,不構成買賣建議", "權重與半衰期為事先設定,未經驗證",
                     "暴增比與 z 只用鉅亨主幹詞文章(有歷史);23 源標題只計入今日提及與熱門詞",
                     "G09 資服輪動不計入總分;AI 族群下跌日且 G09 升溫標「防禦性輪動」,不視為基本面題材升溫"]}
    json.dump(out, open(os.path.join(base, OUT), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return out



if __name__ == "__main__":
    o = run()
    print(f"[cyber] {VERSION} 總分 {o['total']} 暴增比 {o['surge_ratio']} z {o['z']} 基準 {o['baseline_days']} 天;"
          f"鉅亨 {o['sources']['cnyes_articles']} 篇、23源 {o['sources']['src4_titles']} 則;輪動 {o['rotation_flag']}")
    for g in o["groups"][:6]:
        print(f"  {g['id']} {g['kind']} 分數 {g['score']} 比 {g['ratio']} 今日 {g['today_raw']}+{g['today_src4']} {g['top_terms']}")
    print("  受惠股:", [(b["code"], b["name"], b["score"], b["price_pos"]) for b in o["beneficiaries"][:10]])
    print("  受害者:", [(v["code"], v["name"], v["trigger"], v.get("sentence")) for v in o["victims"][:8]], " 觀察:", o["watch_warnings"])
    print("  代號驗證:")
    for r in o["code_check"]:
        print("   ", r)
    print("  資料限制:", o["data_limitation"])
    sys.exit(0)
