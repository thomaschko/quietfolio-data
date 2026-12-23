# -*- coding: utf-8 -*-
"""發酵雷達「資安」題材分組關鍵詞模組 v2026-12-22-cyber(規格:使用者 2026-12-02 cybersecurity_radar_spec.md)

文章來源(2026-12-02 與使用者確認):
- 鉅亨搜尋只搜少數主幹詞(ANCHORS;標題 + 摘要可做同句比對),可指定日期 → 第一次執行回補 BACKFILL_DAYS 天當基準
- src4 的 23 源今日標題(news_sources.fetch_titles_by_source):只計入「今日提及 / 熱門詞 / 個股」,**不計入暴增比與 z**
  (沒有歷史,混入會讓今天相對基準虛胖——與 src1 不混 23 源的理由相同)
計分(theme_groups.py):單篇單組 = group.weight × w;日分數依該組半衰期累積;暴增比 / z 對前 20 天;G09 不計入總分。
輸出 cyber_theme.json;每日分數存 theme_groups_history/cybersecurity.json。只描述,不構成買賣建議;權重未經驗證。

v2026-12-06(使用者 2026-12-05 規格增量 §6b-3~6b-6,設定檔 2026-12-06,23 組 46 檔):
- 量子催化:G15 當日分數 ≥ 前 20 天平均 × 2 → G02 / G07 / G10 當日 ×1.3(G15 不映射受惠股)
- 法規倒數:各組最近的節點剩 ≤180 / 90 / 30 天 → ×1.1 / 1.2 / 1.3,節點過後 30 天內維持 ×1.3
- 倍數只乘在「顯示的組分數」與「個股分數」;暴增比 / z 用未乘倍數的序列(避免倒數跨級時假暴增)
- 個股分數:近 3 天依組窗口半衰期加權;命中 G02 / G07 / G10 / G17 的股票改用 pqc_stage 的窗口(多值取最長)
- 加速股:純度 C / N 且資安營收年增 ≥ 100% → C+ × 0.8;purity_as_of 超過 120 天標 accelerator_stale
- relation_verified=false → 只列「觀察」區;listing=Emerging → 標「興櫃」(代號用櫃買中心興櫃公司清單驗證)
- 新組(G15~G23)從加入日起累積基準,未滿 20 天不算該組暴增比,也不納入總分的暴增比比較

v2026-12-22(使用者 2026-12-23 規格增量 §6b-7、§6b-8,設定檔 2026-12-23,25 組 64 檔):
- 新組 G24 IoT 法規 / G25 資安韌性(同樣從加入日起累積基準)
- 廠商漏洞 victim(theme_groups.vendor_victim_rule)→ 不入任何受惠名單;摘要「晶片／設備漏洞事件」列廠商與 CVE
- benefit_level:direct / material → 受惠排序(前 10);spec → 「規格受惠」區;theme → 觀察區;none → 不進任何受惠名單
- mention_evidence 為 none_found / inferred → 個股分數再 × 0.5
- observe_only(智通)處理同 relation_verified=false;倒數節點 estimated=true → 摘要標「預估」
- risk_notes:PQC 硬體組(G07 / G17)或 IoT 法規組(G24)今日有分數時附在輸出
"""
import datetime as dt
import glob
import json
import os
import re
import sys
import time

import cyber_lead as CL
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
ANCHOR_PREV_DAY_BEFORE_HOUR = 8
TIER_ORDER = {"A": 0, "B": 1, "?": 2, "C+": 3, "C": 4, "N": 5}
QUANTUM_GROUP = "G15_quantum_link"
QUANTUM_MULT_TH = 2.0
PQC_GROUPS = {"G02_pqc", "G07_security_chip", "G10_pqc_network_finance", "G17_pqc_hw_spec"}
PQC_STAGE_ORDER = ["service", "software", "ip_license", "ip_royalty", "module", "chip", "equipment"]
ACCEL_STALE_DAYS = 120
WINDOW_RANK = {"short": 0, "medium": 1, "long": 2}
LEGACY_GROUP_MAX = 14          # G01~G14 是 2026-12-02 起就有的組(基準從歷史第一天算)
DIVERGENCE_PP = 3.0
DIVERGENCE_MIN = 3.0
LEAD_MIN = 50
MAIN_LEVELS = {"direct", "material"}
WEAK_EVIDENCE = {"none_found", "inferred"}
WEAK_EVIDENCE_MULT = 0.5
RISK_NOTE_GROUPS = {"G07_security_chip", "G17_pqc_hw_spec", "G24_iot_compliance"}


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


def fetch_emerging_names(get=None):
    """櫃買中心興櫃公司清單 → (name2code, code2name)。只用來驗證 listing=Emerging 的股票(規格 §1,2026-12-05 使用者同意)"""
    urls = ["https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R",
            "https://www.tpex.org.tw/openapi/v1/tpex_esb_latest_statistics"]
    if get is None:
        from event_theme_radar import _get_retry, UA

        def get(u):     # 櫃買中心憑證鏈缺中繼憑證,沿用雷達既有、限定 tpex.org.tw 的設定
            return _get_retry(u, headers=UA, timeout=20, verify=False).json()
    errs = []
    for u in urls:
        try:
            rows = get(u) or []
        except Exception as e:      # noqa: BLE001
            errs.append(f"{u.rsplit('/', 1)[-1]}: {str(e)[:60]}")
            continue
        n2c, c2n = {}, {}
        for r in rows:
            code = next((str(r[k]).strip() for k in ("SecuritiesCompanyCode", "CompanyCode", "Code", "公司代號") if r.get(k)), None)
            name = next((str(r[k]).strip() for k in ("CompanyAbbreviation", "CompanyName", "Name", "公司簡稱", "公司名稱") if r.get(k)), None)
            if code and name:
                name = re.sub(r"股份有限公司$", "", name)
                n2c.setdefault(name, code)
                c2n.setdefault(code, name)
        if c2n:
            return n2c, c2n, None
        errs.append(f"{u.rsplit('/', 1)[-1]}: 0 筆")
    return {}, {}, "; ".join(errs)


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
                if len(v) > 1 and v[1]:
                    px[c][d + "_v"] = float(v[1])         # 成交量(價先於量用)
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


# ------------------------------------------------------------------ 倍數(§6b-3 ~ 6b-5)
def countdown_mults(cfg, today):
    """→ ({組: {"mult", "date", "event", "days"}}, 下一個節點)。各組取倍數最大的節點;節點過後 30 天內維持最高級"""
    rule = cfg.get("countdown_rule") or {}
    wins, mults = rule.get("window_days") or [180, 90, 30], rule.get("multiplier") or [1.1, 1.2, 1.3]
    out, nxt = {}, None
    for node in sorted(cfg.get("regulatory_countdown") or [], key=lambda x: x["date"]):
        days = (dt.date.fromisoformat(node["date"]) - today).days
        if days >= 0 and nxt is None:
            nxt = {"date": node["date"], "event": node["event"], "days": days, "groups": node.get("groups") or [],
                   "estimated": bool(node.get("estimated")), "also": []}
        elif days >= 0 and nxt["date"] == node["date"]:      # 同一天的其他節點(例:2027-01-01 CNSA 2.0 + 標檢局預估)
            nxt["also"].append({"event": node["event"], "groups": node.get("groups") or [],
                                "estimated": bool(node.get("estimated"))})
        if days < -30 or days > max(wins):
            continue
        mult = mults[-1] if days < 0 else max((m_ for w, m_ in zip(wins, mults) if days <= w), default=1.0)
        for gid in node.get("groups") or []:
            if mult > out.get(gid, {}).get("mult", 1.0):
                out[gid] = {"mult": mult, "date": node["date"], "event": node["event"], "days": days,
                            "estimated": bool(node.get("estimated"))}
    return out, nxt


def quantum_catalyst(cfg, g15_today, g15_hist):
    """G15 當日 ≥ 前 20 天平均 × 2(且平均 > 0)→ ({目標組: 1.3}, 狀態)"""
    g = next((x for x in cfg["groups"] if x["id"] == QUANTUM_GROUP), None)
    if not g:
        return {}, None
    cb = g.get("cross_boost") or {}
    vals = [v for v in g15_hist if v is not None]
    if len(vals) < BASELINE_DAYS:
        return {}, f"G15 基準只有 {len(vals)} 天(需 {BASELINE_DAYS} 天)"
    mu = sum(vals) / len(vals)
    if g15_today > 0 and (mu == 0 or g15_today >= QUANTUM_MULT_TH * mu):
        return {t: cb.get("multiplier", 1.3) for t in cb.get("target_groups") or []}, None
    return {}, None


def effective_tier(st, cfg):
    """→ (tier, 倍數)。純度 C / N 且資安營收年增 ≥ 100% → C+(accelerator_rule)"""
    pm = {k: v for k, v in (cfg.get("purity_multiplier") or {}).items() if k != "def"}
    tier = st.get("purity_tier") or "?"
    ar = cfg.get("accelerator_rule") or {}
    if tier in ("C", "N") and (st.get("security_rev_yoy") or 0) >= 100 and ar:
        return ar.get("tier_label", "C+"), ar.get("multiplier", 0.8)
    return tier, pm.get(tier, 1.0)


def stock_window(st, gid, cfg):
    """個股在某組的窗口:命中 PQC 組且有 pqc_stage → 用 pqc_stage_def 的窗口(多值取最長),否則用組窗口"""
    gw = next((g["window"] for g in cfg["groups"] if g["id"] == gid), "medium")
    if gid in PQC_GROUPS and st.get("pqc_stage"):
        sd = cfg.get("pqc_stage_def") or {}
        ws = [sd[x]["window"] for x in st["pqc_stage"] if x in sd]
        if ws:
            return max(ws, key=lambda w: WINDOW_RANK.get(w, 0))
    return gw


# ------------------------------------------------------------------ 主流程
def score_day(arts, cfg, m, cidx):
    raw, stocks, terms, victims, flags, ment, proj = {}, {}, {}, [], [], set(), set()
    ents, risk = [], []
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
        if (r["groups"].get("G14_security_hw_platform") or {}).get("term") == "新專案":   # §6c-5:新專案 / 開案 / design-win
            proj |= r["mentioned"]
        victims += r["victims"]
        flags += r["flags"]
        ents += [e["name"] for e in r.get("entities") or []]
        risk += r.get("risk_flags") or []
    return {"raw": {k: round(v, 4) for k, v in raw.items()}, "stocks": stocks, "terms": terms,
            "victims": victims, "flags": flags, "mentioned": sorted(ment), "g14_project": sorted(proj),
            "entities": sorted(set(ents)), "risk_flags": risk[:5], "n_articles": len(arts)}


def run(base=".", now=None, search=None, fetch4=None, names=None, pcc_get=None, sleep=time.sleep, emerging=None):
    print(f"[cyber] {VERSION}")
    now = now or dt.datetime.now(TPE)
    # 2026-12-03:跟雷達一樣,台北 08:00 前執行(排程延誤過午夜、手動補跑)以前一天當「今天」(event_theme_radar.ANCHOR_PREV_DAY_BEFORE_HOUR)
    today = now.date() - dt.timedelta(days=1) if now.hour < ANCHOR_PREV_DAY_BEFORE_HOUR else now.date()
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
    emg = [s for s in cfg["stocks"] if s.get("listing") == "Emerging"]
    if emg and code2name:
        en2c, ec2n, eerr = fetch_emerging_names() if emerging is None else emerging
        if eerr:
            limits.append(f"興櫃公司清單取得失敗,興櫃股({'、'.join(s['name'] for s in emg)})無法驗證、剔除:{eerr[:100]}")
        name2code, code2name = dict(en2c, **name2code), dict(ec2n, **code2name)
    if code2name:
        stocks_ok, vtable = verify_stocks(cfg, name2code, code2name)
    else:
        stocks_ok, vtable = [s for s in cfg["stocks"] if s.get("code")], []
    cfg = dict(cfg, stocks=stocks_ok)
    cidx = company_name_index({c: n for c, n in code2name.items() if c not in {s["code"] for s in emg}} if emg else code2name)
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
    since = hist.setdefault("group_since", {})
    for g in cfg["groups"]:
        if g["id"] not in since:
            num = int(re.match(r"G(\d+)", g["id"]).group(1)) if re.match(r"G\d+", g["id"]) else 99
            since[g["id"]] = first.isoformat() if num <= LEGACY_GROUP_MAX else today.isoformat()
    json.dump(hist, open(os.path.join(base, HIST_PATH), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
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
    # 暴增比只比「基準滿 20 天的組」(新組加入當天不會讓總分相對基準虛胖)
    base_start = (today - dt.timedelta(days=BASELINE_DAYS)).isoformat()
    full = [g for g in gcfg if g not in EXCLUDE_TOTAL and since.get(g, today.isoformat()) <= base_start]
    cmp_series = [sum(series[g][i] for g in full) for i in range(len(cal))]
    tot_stat = TG.surge_stats(cmp_series[-1 - BASELINE_DAYS:-1], cmp_series[-1], BASELINE_DAYS)
    newg = sorted(g for g in gcfg if since.get(g, "") > base_start)
    if newg:
        limits.append(f"新組 {len(newg)} 個({newg[0][:3]}…{newg[-1][:3]})自 {min(since[g] for g in newg)} 起累積基準,"
                      f"滿 {BASELINE_DAYS} 天前不算該組暴增比,也不納入總分暴增比的比較")
    if tot_stat["insufficient"]:
        limits.append(f"基準只有 {tot_stat['baseline_days']} 天(需 {BASELINE_DAYS} 天),暴增比與 z 暫不計算")

    recent_keys = [(today - dt.timedelta(days=i)).isoformat() for i in range(RECENT_STOCK_DAYS)]
    # 倍數:量子催化(G15 原始日分數 vs 前 20 天)× 法規倒數
    g15n = max(0, (today - dt.date.fromisoformat(since.get(QUANTUM_GROUP, today.isoformat()))).days)
    qm, q_note = quantum_catalyst(cfg, raw_series.get(QUANTUM_GROUP, [0])[-1] if QUANTUM_GROUP in raw_series else 0,
                                  raw_series.get(QUANTUM_GROUP, [])[-1 - min(BASELINE_DAYS, g15n):-1] if g15n else [])
    if q_note:
        limits.append("量子催化:" + q_note)
    cdm, next_node = countdown_mults(cfg, today)
    gmult = {gid: round(qm.get(gid, 1.0) * cdm.get(gid, {}).get("mult", 1.0), 3) for gid in gcfg}
    groups = []
    for gid, g in gcfg.items():
        gn = max(0, (today - dt.date.fromisoformat(since.get(gid, today.isoformat()))).days)
        st = TG.surge_stats(series[gid][-1 - min(BASELINE_DAYS, gn):-1] if gn else [], series[gid][-1], BASELINE_DAYS)
        tc = {}
        for k in recent_keys:
            dd = hist["days"].get(k) or {}
            for part in ("cnyes", "src4") if k == today.isoformat() else ("cnyes",):
                for t, n in ((dd.get(part) or {}).get("terms") or {}).get(gid, {}).items():
                    tc[t] = tc.get(t, 0) + n
        today_d = hist["days"].get(today.isoformat()) or {}
        groups.append({"id": gid, "name": g["name"], "window": g["window"], "kind": KIND[g["window"]],
                       "in_total": gid not in EXCLUDE_TOTAL, "no_stock_map": bool(g.get("no_stock_map")),
                       "score": round(series[gid][-1] * gmult[gid], 3), "score_raw": round(series[gid][-1], 3),
                       "multipliers": {"quantum": qm.get(gid, 1.0), "countdown": cdm.get(gid, {}).get("mult", 1.0)},
                       "since": since.get(gid), "ratio": st["ratio"], "z": st["z"],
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
    sc, ents, risk = {}, [], []
    cfg_st = {s_["code"]: s_ for s_ in stocks_ok}
    for age, k in enumerate(recent_keys):
        dd = hist["days"].get(k) or {}
        for part in ("cnyes", "src4"):
            p = dd.get(part) or {}
            ents += p.get("entities") or []
            risk += p.get("risk_flags") or []
            for v in p.get("victims") or []:
                if v["code"] not in vcodes:
                    vcodes.add(v["code"])
                    victims.append({"code": v["code"], "name": v["name"], "trigger": v["trigger"], "date": k,
                                    "sentence": v.get("sentence"), "kind": v.get("kind", "incident"),
                                    "term": v.get("term"), "cve": v.get("cve") or [], "penalty": v.get("penalty")})
            flags += p.get("flags") or []
            ment |= set(p.get("mentioned") or [])
            for code, gs in (p.get("stocks") or {}).items():
                sc.setdefault(code, {})
                for gid, v in gs.items():
                    bg = gid.split("@")[0]
                    if bg in gcfg:     # 依窗口半衰期衰減(PQC 組用個股 pqc_stage 的窗口),再乘當日組倍數
                        w = stock_window(cfg_st.get(code, {}), bg, cfg)
                        v = v * TG.decay_factor(cfg["windows"][w]["half_life_days"], age) * gmult.get(bg, 1.0)
                    sc[code][gid] = round(sc[code].get(gid, 0) + v, 4)
    watch = {w["code"]: w for w in cfg.get("watch_negative_stocks", [])}
    byname = {s["code"]: s for s in stocks_ok}
    am = cfg.get("ai_capability_multiplier") or {}
    am_groups = set(am.get("applies_to_groups") or [])
    # 領先指標(§6c)
    fm = None
    tok = os.environ.get("FINMIND_TOKEN", "").strip()
    if tok:
        from theme_page_build import FinMind
        fm = FinMind(tok, budget=2 * len(stocks_ok) + 5)
    lead, lead_limits = CL.cyber_lead_signals(stocks_ok, hist["days"], today, days_px, px, base, fm, pcc_get, sleep)
    limits += lead_limits
    bens, observe, spec_bens = [], [], []
    for code, gs in sc.items():
        if code in vcodes or code in watch or code not in byname:
            continue
        st_ = byname[code]
        level = st_.get("benefit_level") or "material"
        if level == "none":
            continue                                       # §6b-8:查無資安關聯 → 不進任何受惠名單
        tier, pmul = effective_tier(st_, cfg)
        # §6b-2:AI 防禦能力倍數只用在 G01 / G08 / G13;§6b:純度倍數乘在最後
        amul = am.get(st_.get("ai_capability") or "none", 1.0)
        raw_ = sum(v * (amul if g in am_groups else 1.0) for g, v in gs.items())
        emul = WEAK_EVIDENCE_MULT if st_.get("mention_evidence") in WEAK_EVIDENCE else 1.0
        tot = round(raw_ * pmul * emul, 2)
        if tot <= 0:
            continue
        tags = []
        if tier == "C" and level in MAIN_LEVELS:
            if not rot:
                continue                                   # C 級只在輪動訊號成立時列出
            tags.append("輪動／低純度")
        if tier == "C+":
            tags.append("資安加速")
        if st_.get("pqc_embedded") and st_.get("purity_tier") == "N":
            tags.append("規格受惠（無獨立營收）")
        if st_.get("listing") == "Emerging":
            tags.append("興櫃")
        if any(g.endswith("@proxy") and v > 0 for g, v in gs.items()):
            tags.append("未上市實體帶動")
        hit_groups = sorted({g.split("@")[0] for g, v in gs.items() if g != "_mention" and v > 0})
        row = {"code": code, "name": st_["name"], "score": tot, "raw_score": round(raw_, 2),
               "purity_tier": tier, "cyber_rev_pct": st_.get("cyber_rev_pct"),
               "benefit_level": level, "mention_evidence": st_.get("mention_evidence"),
               "mention_source": st_.get("mention_source"),
               "ai_native": st_.get("ai_capability") == "native", "tags": tags + lead.get(code, {}).get("tags", []),
               "lead_score": lead.get(code, {}).get("score"), "groups": hit_groups,
               "pqc_stage": st_.get("pqc_stage") or [], "listing": st_.get("listing"),
               "windows": {g: stock_window(st_, g, cfg) for g in hit_groups if g in gcfg},
               "multipliers": {"group": {g: gmult.get(g, 1.0) for g in hit_groups if gmult.get(g, 1.0) != 1.0},
                               "purity": pmul, "ai": amul if any(g in am_groups for g in hit_groups) else 1.0,
                               "evidence": emul},
               "mentioned": "_mention" in gs, "price_pos": price_pos(code, days_px, px)}
        if not st_.get("relation_verified", True) or st_.get("observe_only") or level == "theme":
            observe.append(row)
        elif level == "spec":
            spec_bens.append(row)
        else:
            bens.append(row)
    bens.sort(key=lambda x: (TIER_ORDER.get(x["purity_tier"], 9), -x["score"]))
    spec_bens.sort(key=lambda x: -x["score"])
    observe.sort(key=lambda x: -x["score"])
    # 晶片／設備漏洞事件(§6b-7)
    chip_vuln = [{"code": v["code"], "name": v["name"], "term": v.get("term"), "cve": v.get("cve") or [], "date": v["date"]}
                 for v in victims if v.get("kind") == "vendor"]
    graw = {g["id"]: g["today_raw"] + g["today_src4"] for g in groups}
    risk_notes = list(cfg.get("risk_notes") or []) if any(graw.get(g, 0) > 0 for g in RISK_NOTE_GROUPS) else []
    # PQC 傳導進度(近 7 天,依 pqc_stage 彙總 PQC 組的個股原始分數)
    prog = {k: 0.0 for k in PQC_STAGE_ORDER}
    for i in range(7):
        dd = hist["days"].get((today - dt.timedelta(days=i)).isoformat()) or {}
        for part in ("cnyes", "src4"):
            for code, gs in ((dd.get(part) or {}).get("stocks") or {}).items():
                stg = (cfg_st.get(code) or {}).get("pqc_stage") or []
                v = sum(x for g, x in gs.items() if g.split("@")[0] in PQC_GROUPS and x > 0)
                for sg in stg:
                    if sg in prog:
                        prog[sg] += v / len(stg)
    pqc_progress = [{"stage": k, "desc": ((cfg.get("pqc_stage_def") or {}).get(k) or {}).get("desc"), "score": round(v, 2)}
                    for k, v in prog.items()]
    accel_stale = [{"code": s_["code"], "name": s_["name"], "as_of": s_.get("purity_as_of")} for s_ in stocks_ok
                   if effective_tier(s_, cfg)[0] == "C+" and (not s_.get("purity_as_of") or
                                                             (today - dt.date.fromisoformat(s_["purity_as_of"])).days > ACCEL_STALE_DAYS)]
    rf, seen_rf = [], set()
    for r_ in risk:
        if r_["flag"] not in seen_rf:
            seen_rf.add(r_["flag"])
            rf.append(r_)
    # 純度資料過期(as_of 超過 400 天或沒填)
    stale = [{"code": s_["code"], "name": s_["name"], "as_of": s_.get("purity_as_of")} for s_ in stocks_ok
             if not s_.get("purity_as_of") or (today - dt.date.fromisoformat(s_["purity_as_of"])).days > 400]
    # 背離:當日 C 級平均漲幅 − A 級 ≥ 3 個百分點且 C 級 ≥ +3% → 資金追逐低純度資安股
    div = None
    if len(days_px) >= 2:
        a_, b_ = days_px[-2], days_px[-1]
        def ret(c):
            return (px[c][b_] / px[c][a_] - 1) * 100 if c in px and a_ in px[c] and b_ in px[c] else None
        ra = [x for x in (ret(s_["code"]) for s_ in stocks_ok if s_.get("purity_tier") == "A") if x is not None]
        rc = [x for x in (ret(s_["code"]) for s_ in stocks_ok if s_.get("purity_tier") == "C") if x is not None]
        if ra and rc:
            ma, mc = sum(ra) / len(ra), sum(rc) / len(rc)
            div = {"day": b_, "a_mean_pct": round(ma, 2), "c_mean_pct": round(mc, 2),
                   "flag": mc - ma >= DIVERGENCE_PP and mc >= DIVERGENCE_MIN}
    # 領先訊號 + 未反映 候選(lead ≥ 50、純度 A/B、價格位置 🟢/🟡)
    cands = []
    for s_ in stocks_ok:
        L = lead.get(s_["code"]) or {}
        pp = price_pos(s_["code"], days_px, px)
        if (L.get("score") or 0) >= LEAD_MIN and s_.get("purity_tier") in ("A", "B") and pp in ("🟢", "🟡"):
            cands.append({"code": s_["code"], "name": s_["name"], "lead_score": L["score"], "purity_tier": s_["purity_tier"],
                          "price_pos": pp, "parts": L.get("parts")})
    hist["days"].setdefault(today.isoformat(), {})["candidates"] = [c["code"] for c in cands]
    json.dump(hist, open(os.path.join(base, HIST_PATH), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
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
           "beneficiaries": bens[:15], "spec_beneficiaries": spec_bens[:10], "observe": observe[:10],
           "victims": victims, "chip_vuln": chip_vuln, "risk_notes": risk_notes, "watch_warnings": warnings,
           "quantum_catalyst": sorted(qm), "countdown": {g: v for g, v in cdm.items()}, "next_node": next_node,
           "pqc_progress": pqc_progress, "risk_flags": rf, "unlisted_entities": sorted(set(ents)),
           "accelerator_stale": accel_stale,
           "lead": {c: v for c, v in lead.items() if v.get("score") or v.get("tags") or v.get("parts")},
           "lead_candidates": cands, "divergence": div, "purity_stale": stale,
           "penalties": flags[-10:],
           "sources": {"cnyes_articles": len(arts), "cnyes_anchors": ANCHORS, "src4_titles": len(a4)},
           "code_check": vtable, "data_limitation": limits,
           "notes": ["只描述新聞熱度,不構成買賣建議", "權重與半衰期為事先設定,未經驗證",
                     "暴增比與 z 只用鉅亨主幹詞文章(有歷史);23 源標題只計入今日提及與熱門詞",
                     "G09 資服輪動不計入總分;AI 族群下跌日且 G09 升溫標「防禦性輪動」,不視為基本面題材升溫",
                     "個股分數 × 純度倍數(A 1.0 / B 0.6 / ? 0.4 / C 0.25 / N 0.3);G01 / G08 / G13 另 × AI 防禦能力倍數;排序先純度再分數",
                     "lead_score(0–100)配分照規格,未經驗證;只描述",
                     "組分數 ×(量子催化 1.3)×(法規倒數 1.1/1.2/1.3)→ 個股 × 純度 × AI;暴增比用未乘倍數的序列",
                     "C+ = 純度 C / N 但資安營收年增 ≥ 100%(× 0.8);relation_verified=false 的股票只列觀察區",
                     "未上市實體(TWCA 等)與資安關鍵詞同句 → 計入對應組,proxy 個股得 0.3 倍",
                     "受惠排序只收 benefit_level direct / material;spec 列「規格受惠」區;theme 列觀察區;none 不列",
                     "揭露證據 none_found / inferred 的個股分數 × 0.5",
                     "廠商漏洞(vendor_victim_terms + 漏洞 / CVE / 後門…同句)→ 標 victim,不入受惠名單"]}
    json.dump(out, open(os.path.join(base, OUT), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return out



if __name__ == "__main__":
    o = run()
    print(f"[cyber] {VERSION} 總分 {o['total']} 暴增比 {o['surge_ratio']} z {o['z']} 基準 {o['baseline_days']} 天;"
          f"鉅亨 {o['sources']['cnyes_articles']} 篇、23源 {o['sources']['src4_titles']} 則;輪動 {o['rotation_flag']}")
    for g in o["groups"][:6]:
        print(f"  {g['id']} {g['kind']} 分數 {g['score']} 比 {g['ratio']} 今日 {g['today_raw']}+{g['today_src4']} {g['top_terms']}")
    print("  受惠股:", [(b["code"], b["name"], b["purity_tier"], b["score"], b["price_pos"], b["tags"]) for b in o["beneficiaries"][:12]])
    print("  領先分數:", sorted(((c, v["score"], v["tags"]) for c, v in o["lead"].items()), key=lambda x: -x[1])[:12])
    for c, v in list(o["lead"].items())[:40]:
        if v.get("parts"):
            print("   ", c, v["parts"])
    print("  領先＋未反映候選:", [(x["code"], x["name"], x["lead_score"]) for x in o["lead_candidates"]],
          " 背離:", o["divergence"], " 純度待更新:", len(o["purity_stale"]))
    print("  規格受惠:", [(b["code"], b["name"], b["score"]) for b in o["spec_beneficiaries"][:8]])
    print("  晶片漏洞:", o["chip_vuln"], " 風險提醒:", len(o["risk_notes"]))
    print("  受害者:", [(v["code"], v["name"], v["trigger"], v.get("sentence")) for v in o["victims"][:8]], " 觀察:", o["watch_warnings"])
    print("  代號驗證:")
    for r in o["code_check"]:
        print("   ", r)
    print("  資料限制:", o["data_limitation"])
    sys.exit(0)
