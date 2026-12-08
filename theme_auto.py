# -*- coding: utf-8 -*-
"""
theme_auto.py — 建議關注趨勢題材:自動選題材與個股、共振熱度、AI 三句話草稿、系統預設認錯條件(2026-11-09)
============================================================
一、自動選題材(select_themes)
  雷達 daily_digest.json 的詞 → theme_auto_map.json 的固定題材(對不到的詞列在 unmatched,不自行發明題材):
    發酵前(B)、關鍵字暴增(D、D2 surge/new)、雙邊確認(G dual_confirmed)、新題材(E)
  美股:us_tw_resonance.json 詞組標「共振 / 美股升溫」或近 30 天新聞稿 ≥ 3 家
  台股籌碼:題材個股中「集保大戶增 + 外資自營商買超(或共識頁融資+法人同向買)」≥ 2 檔且多於反向(同 us_tw_resonance 規則)
  共振熱度 = 以上 6 個來源中有幾個成立(0–6,逐項列出,不是加權分數;只用來排序題材與熱力圖上色)。
  固定題材(800V HVDC、CPO、ASIC)一定保留;其他需至少 1 個雷達或美股來源,依熱度、暴增倍數排序,總數 ≤ max_themes。
  個股:題材籃子 → My-TW-Coverage → 雷達點名,去重後最多 max_stocks_per_theme 檔。
  連續天數:auto_state.json 記錄每個題材有雷達 / 美股訊號的日期。
二、AI 三句話草稿(draft_notes):沿用 llm_client(Gemini → Groq → OpenRouter,免費額度);
  只給本頁已整理的資料(命中詞、個股名稱、美股詞組詞),不讓模型上網補數字;頁面標「AI 草稿,需人工核對」。
  輸入沒變且 7 天內 → 不重算。含禁用字眼(買進、賣出、推薦、目標價、主力、必漲)→ 丟棄。
三、系統預設認錯條件(auto_kill):個股第一次被分到「已證明 / 開始出現」時建立版本 0 兩條(月營收年增連 2 月 < 0、毛利率連 2 季下降),
  只新增不修改(kill_auto.json append-only);使用者在 Sheet 寫的任何版本(≥ 1)會取代,系統預設留在舊版本紀錄。
全部是研究排序用的描述,不是買賣訊號。
"""
import datetime as dt
import hashlib
import json
import os
import re
import time

FORBIDDEN = ("買進", "賣出", "推薦", "目標價", "主力", "必漲", "加碼", "減碼")
SIGNALS = [("preferment", "發酵前"), ("surge", "關鍵字暴增"), ("dual", "雙邊確認"), ("new", "新題材"),
           ("discovery", "主動發現"), ("intl_flow", "國際金流"), ("us", "美股升溫"), ("sellside", "投行觀點"),
           ("social", "社群討論"), ("tw_chip", "台股籌碼同向")]
# 2026-11-15 審查 T1(使用者核准):前 4 項都來自同一份雷達摘要(daily_digest.json),不是獨立來源 →
#   熱度改成 3 類:雷達(4 項任一)/ 美股 / 台股籌碼,0–3。6 項訊號仍逐項顯示。
#   熱度歷史改存 auto_state 的 heat3(舊的 0–6 紀錄 heat 保留不動,不混用)。
HEAT_GROUPS = [("radar", "雷達", ("preferment", "surge", "dual", "new")), ("discovery", "主動發現", ("discovery",)),
               ("intl_flow", "國際金流", ("intl_flow",)), ("us", "美股", ("us", "sellside")),
               ("social", "社群", ("social",)), ("tw_chip", "台股籌碼", ("tw_chip",))]
# 2026-12-03 第 2 / 3 階段:國際金流(group_flow.json 族群成交值)、投行觀點(src7,與美股法說同屬「海外企業端」一類)、
#   社群(social_heat.json:Google Trends 熱搜、PTT 股票版標題、Hacker News 標題)
# 2026-12-03 v2026-12-03-dyn:加「主動發現」類(theme_tracker 23 源跨源 / AI 語意萃取的連續追蹤、Gemini 上網搜尋;不在雷達摘要的計數裡)
#   動態題材池(theme_dynamic.py)的題材與固定清單一起參與;非固定題材改用上下頁門檻(LIFE)
FLOW_MAX_AGE_DAYS = 4
SOCIAL = {"min_count": 3, "mult": 2.0, "base_days": 5, "keep_days": 30}
LIFE = {"promote_days": 3, "promote_need": 2, "promote_min_groups": 2, "min_stocks": 4,
        "retain_days": 10, "max_new_per_day": 2}


def heat_of(signals):
    """→ (熱度 0–3, 命中的類別名稱)"""
    hit = [name for _, name, keys in HEAT_GROUPS if any(k in signals for k in keys)]
    return len(hit), hit
AI_REFRESH_DAYS = 7
CYBER_SURGE_RATIO = 1.5
CYBER_SURGE_Z = 2.0
AUTO_DIR = "theme_page"


def _read(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def match_terms(term, tmap):
    """雷達詞 → 題材 id 列表:完全相同(不分大小寫),或別名(≥ 3 字元)包含在詞中。
    v2026-11-16-space:詞若完全等於某題材的名稱/別名,只歸那些題材,不再以子字串另歸其他題材
    (例:「太空資料中心」歸 space_compute,不因含「資料中心」也算 ai_server)。"""
    t = str(term or "").strip().lower()
    if not t:
        return []
    exact, out = [], []
    for tid, d in tmap.items():
        als = [a.lower() for a in [d["name"]] + d.get("aliases", [])]
        if t in als:
            exact.append(tid)
        elif any(len(al) >= 3 and _contains(t, al) for al in als):
            out.append(tid)
    return exact or out


def _contains(t, al):
    """子字串比對;英數別名要求前面不是英文字母(v2026-12-04:「SiC」不再命中「ASIC客製化晶片」)"""
    if re.fullmatch(r"[0-9a-z.+\-/ ]+", al):
        return re.search(r"(?<![a-z])" + re.escape(al), t) is not None
    return al in t


def radar_hits(digest, tmap):
    """→ ({theme_id: {signal: [詞]}}, {theme_id: [代號]}, {theme_id: 最大暴增倍數}, unmatched)"""
    hits, codes, ratio, unmatched = {}, {}, {}, []
    if not digest:
        return hits, codes, ratio, unmatched

    def add(sig, term, cs=(), r=None):
        ids = match_terms(term, tmap)
        if not ids:
            unmatched.append(term)
        for i in ids:
            hits.setdefault(i, {}).setdefault(sig, []).append(term)
            codes.setdefault(i, [])
            codes[i] += [c for c in cs or [] if c not in codes[i]]
            if r:
                ratio[i] = max(ratio.get(i, 0), r)
    for x in digest.get("B_preferment_themes") or []:
        add("preferment", x.get("theme"), x.get("codes"), x.get("ratio"))
    for x in digest.get("D_surge_themes") or []:
        add("surge", x.get("theme"), x.get("codes"), x.get("ratio"))
    for x in digest.get("D2_term_heat") or []:
        if x.get("status") in ("surge", "new"):
            add("surge", x.get("term"), x.get("codes"), x.get("ratio"))
    for x in digest.get("G_cross_confirmed") or []:
        if x.get("dual_confirmed"):
            add("dual", x.get("theme"))
    for x in digest.get("E_new_candidates") or []:
        add("new", x.get("term"), x.get("stocks"))
    # 2026-12-02:資安題材分組模組(cyber_theme.py)總熱度暴增 → 資安「關鍵字暴增」(門檻同 src1 1.5 倍,另要 z ≥ 2)
    cy = digest.get("cyber") or {}
    if (cy.get("surge_ratio") or 0) >= CYBER_SURGE_RATIO and (cy.get("z") or 0) >= CYBER_SURGE_Z:
        add("surge", "資安", [b.get("code") for b in cy.get("beneficiaries") or [] if b.get("code")], cy.get("surge_ratio"))
    return hits, codes, ratio, sorted(set(u for u in unmatched if u))


def discovery_hits(base, tmap, asof):
    """「主動發現」類:theme_dynamic.collect_terms 的 discovery 詞 → 題材 id → [詞]"""
    try:
        import theme_dynamic as TD
        terms = TD.collect_terms(base, asof)
    except Exception:      # noqa: BLE001
        return {}
    out = {}
    for t, v in terms.items():
        if "discovery" not in v["families"]:
            continue
        for i in match_terms(t, tmap):
            out.setdefault(i, []).append(t)
    return out


def intl_flow_hits(base, tmap, asof):
    """國際金流:題材對應的族群(baskets / flow_baskets)在 group_flow.json:跨市場共識流入、海外先動、
    或方向向上且 ≥ 2 個市場成交值偏熱(至少 1 個海外)→ 訊號。資料超過 FLOW_MAX_AGE_DAYS 天不用。"""
    g = _read(os.path.join(base, "group_flow.json"), {}) or {}
    try:
        if (asof - dt.date.fromisoformat(str(g.get("generated") or "")[:10])).days > FLOW_MAX_AGE_DAYS:
            return {}
    except ValueError:
        return {}
    hot = {}
    for x in g.get("themes") or []:
        hu = x.get("hot_up") or []
        why = None
        if x.get("status") == "consensus" and x.get("direction") == "up":
            why = "跨市場共識流入"
        elif x.get("overseas_lead"):
            why = "海外先動"
        elif x.get("direction") == "up" and len(hu) >= 2 and any(m != "tw" for m in hu):
            why = "成交值偏熱:" + "、".join({"tw": "台", "us": "美", "jp": "日", "kr": "韓"}.get(m, m) for m in hu)
        if why:
            hot[x["theme"]] = why
    out = {}
    for tid, d in tmap.items():
        for b in d.get("flow_baskets") or d.get("baskets") or []:
            if b in hot:
                out.setdefault(tid, []).append(f"{b}({hot[b]})")
    return out


def sellside_hits(base, tmap):
    """投行觀點:src7 sellside_insights.json 的 theme_heat surge → 對到題材"""
    s = _read(os.path.join(base, "sellside_insights.json"), {}) or {}
    out = {}
    for x in s.get("theme_heat") or []:
        if x.get("surge"):
            for i in match_terms(x.get("theme"), tmap):
                out.setdefault(i, []).append(f"{x['theme']}({'、'.join(x.get('banks') or [])})")
    return out


def _title_hit(title, words, ascii_only=False):
    t = title or ""
    for w in words:
        if not w:
            continue
        if re.fullmatch(r"[\x00-\x7f]+", w):
            if len(w) >= 3 and re.search(r"(?<![A-Za-z0-9])" + re.escape(w) + r"(?![A-Za-z0-9])", t, re.I):
                return True
        elif not ascii_only and len(w) >= 2 and w in t:
            return True
    return False


def social_signal(tid, d, codes, social, st, day, names):
    """社群:Google Trends 熱搜命中題材詞 / 個股代號或名稱 → 訊號;
    PTT + HN 標題提及數 ≥ min_count 且 ≥ 前 base_days 天以上平均 × mult → 訊號(次數存 auto_state[tid]["social"])"""
    if not social:
        return None
    try:
        from theme_groups import COMMON_WORD_NAMES
    except Exception:      # noqa: BLE001
        COMMON_WORD_NAMES = set()
    words = [d.get("name")] + list(d.get("aliases") or [])
    snames = [n for n in (names.get(c) for c in codes) if n and len(n) >= 2 and n not in COMMON_WORD_NAMES]
    out = []
    for g in social.get("gt") or []:
        q = g.get("q") or ""
        if q in codes or _title_hit(q, words + snames) or any(_title_hit(n, words) for n in g.get("news") or []):
            out.append("Google 熱搜:" + q)
    cnt = sum(1 for t in social.get("ptt") or [] if _title_hit(t, words + snames)) + \
        sum(1 for t in social.get("hn") or [] if _title_hit(t, words, ascii_only=True))
    rec = st.setdefault(tid, {}).setdefault("social", {})
    rec[day] = cnt
    for k in sorted(rec)[:-SOCIAL["keep_days"]]:
        del rec[k]
    prev = [rec[k] for k in sorted(rec) if k < day]
    if cnt >= SOCIAL["min_count"] and len(prev) >= SOCIAL["base_days"] and cnt >= SOCIAL["mult"] * max(sum(prev) / len(prev), 0.5):
        out.append(f"PTT / HN 標題 {cnt} 則(前 {len(prev)} 天平均 {sum(prev) / len(prev):.1f})")
    return out[:6] or None


def lifecycle_select(cands, st, day, slots, base="."):
    """非固定題材的上下頁(2026-12-03 v2026-12-03-dyn,門檻見 LIFE):
    升上:最近 promote_days 天中 ≥ promote_need 天有 ≥ promote_min_groups 類訊號,且個股 ≥ min_stocks;每天最多 max_new_per_day 個
    留下:最近 retain_days 天有任 1 類訊號;下架:否則(保留歷史)。名額不夠時,熱度低的先下。
    第一次執行:以目前頁面上的題材為起點(避免整頁重排)。"""
    L = st.setdefault("_lifecycle", {"active": {}, "log": []})
    by = {c["id"]: c for c in cands}
    for c in cands:
        fam = st.setdefault(c["id"], {"first": None, "days": []}).setdefault("fam", {})
        fam[day] = c["auto"]["heat_groups"]
        for k in sorted(fam)[:-30]:
            del fam[k]

    def recent(cid, n):
        fam = (st.get(cid) or {}).get("fam") or {}
        return [fam[d] for d in sorted(d for d in fam if d <= day)[-n:]]
    act = L["active"]
    if not act and not L.get("bootstrapped"):
        idx = _read(os.path.join(base, AUTO_DIR, "index.json"), {}) or {}
        prev = [t["id"] for t in idx.get("themes") or [] if t.get("id") in by and (t.get("auto") or {}).get("selected") != "固定"]
        if not prev:              # 沒有舊頁面 → 用舊規則(有雷達 / 美股訊號、依熱度)起步
            prev = sorted((c["id"] for c in cands if any(k in c["auto"]["signals"] for k in ("preferment", "surge", "dual", "new", "us"))),
                          key=lambda cid: (-by[cid]["auto"]["heat"], -(by[cid]["auto"]["max_ratio"] or 0), cid))[:slots]
        for cid in prev:
            act[cid] = {"since": day, "reason": "bootstrap"}
        L["bootstrapped"] = day
    log = []
    keep = []
    for cid in list(act):
        if cid not in by:
            log.append({"date": day, "id": cid, "action": "drop", "why": "不在候選(固定清單或動態池已移除)"})
            del act[cid]
        elif any(recent(cid, LIFE["retain_days"])):
            keep.append(cid)
        else:
            log.append({"date": day, "id": cid, "action": "drop", "why": "%d 天沒有任何訊號" % LIFE["retain_days"]})
            del act[cid]
    rank = lambda cid: (-by[cid]["auto"]["heat"], -(by[cid]["auto"]["max_ratio"] or 0), cid)   # noqa: E731
    keep.sort(key=rank)
    for cid in keep[slots:]:
        log.append({"date": day, "id": cid, "action": "drop", "why": "名額不足(熱度較低)"})
        del act[cid]
    keep = keep[:slots]
    elig = [cid for cid in by if cid not in act and by[cid]["auto"]["n_stocks"] >= LIFE["min_stocks"]
            and sum(1 for g in recent(cid, LIFE["promote_days"]) if len(g) >= LIFE["promote_min_groups"]) >= LIFE["promote_need"]]
    elig.sort(key=rank)
    for cid in elig[:min(LIFE["max_new_per_day"], slots - len(keep))]:
        act[cid] = {"since": day, "reason": "promote", "groups": by[cid]["auto"]["heat_groups"]}
        log.append({"date": day, "id": cid, "action": "promote", "groups": by[cid]["auto"]["heat_groups"],
                    "dynamic": bool(by[cid].get("dynamic"))})
        keep.append(cid)
    L["log"] = (L.get("log") or [])[-300:] + log
    L["candidates_today"] = {"date": day, "eligible": elig, "active": list(act)}
    keep.sort(key=rank)
    return [by[c] for c in keep]


def tw_chip_signal(codes, base):
    """題材個股的籌碼同向檔數(沿用 us_tw_resonance 的規則)"""
    import us_tw_resonance as R
    _, stocks, cmem, _ = R.tw_side(base)
    rows = [R.stock_row(c, stocks, cmem) for c in codes]
    up = sum(1 for r in rows if r[5] == "up")
    dn = sum(1 for r in rows if r[5] == "down")
    return up, dn, up >= R.RES_CFG["tw_min_n"] and up > dn


def select_themes(base=".", asof=None):
    asof = asof or dt.date.today()
    cfg = _read(os.path.join(base, "theme_auto_map.json"), {}) or {}
    tmap = dict(cfg.get("themes") or {})
    dyn_doc = _read(os.path.join(base, "theme_auto_dynamic.json"), {}) or {}
    for tid, d in (dyn_doc.get("themes") or {}).items():
        if tid not in tmap:
            tmap[tid] = d
    for sid, terms in (dyn_doc.get("alias_ext") or {}).items():     # LLM 判定屬於既有題材的新詞 → 加入別名
        if sid in tmap:
            tmap[sid] = dict(tmap[sid], aliases=list(dict.fromkeys((tmap[sid].get("aliases") or []) + list(terms))),
                             alias_ext=sorted(terms))
    digest = _read(os.path.join(base, "daily_digest.json"))
    cov = (_read(os.path.join(base, "margin_share_themes.json"), {}) or {}).get("themes") or {}
    bas = (_read(os.path.join(base, "intl_theme_baskets.json"), {}) or {}).get("themes") or {}
    biz = (_read(os.path.join(base, "coverage_business.json"), {}) or {}).get("stocks") or {}
    res = _read(os.path.join(base, "us_tw_resonance.json"), {}) or {}
    groups = {g["g"]: g for g in res.get("groups") or []}
    hits, rcodes, ratio, unmatched = radar_hits(digest, tmap)
    disc = discovery_hits(base, tmap, asof)
    flow = intl_flow_hits(base, tmap, asof)
    sell = sellside_hits(base, tmap)
    social = _read(os.path.join(base, "social_heat.json"), {}) or {}
    names = {c: v.get("name") for c, v in ((_read(os.path.join(base, "coverage_business.json"), {}) or {}).get("stocks") or {}).items()}
    st_soc = (_read(os.path.join(base, AUTO_DIR, "auto_state.json"), {}) or {})
    day_soc = (digest or {}).get("date")
    day_soc = "%s-%s-%s" % (day_soc[:4], day_soc[4:6], day_soc[6:]) if day_soc and len(day_soc) == 8 else asof.isoformat()
    cap = int(cfg.get("max_stocks_per_theme", 12))
    cands = []
    for tid, d in tmap.items():
        # 2026-11-09:順序改為 題材籃子(人工挑的核心公司)→ My-TW-Coverage → 雷達點名。
        # My-TW-Coverage 的分類常偏下游(例如 HBM 分類多為伺服器組裝廠),放前面會把核心公司擠出 12 檔上限
        # 2026-11-12:對照表可加 exclude(不列入本題材)與 extra(人工指定,排在題材籃子之後),例如定穎投控歸 PCB 不歸 ASIC
        stocks, seen = [], {str(c) for c in d.get("exclude") or []}
        for name in d.get("baskets") or []:
            for c in (bas.get(name) or {}).get("tw") or []:
                if c not in seen:
                    seen.add(c)
                    stocks.append((c, "題材籃子 " + name))
        for c in d.get("extra") or []:
            c = str(c)
            if c not in seen:
                seen.add(c)
                stocks.append((c, "對照表指定"))
        # 2026-11-16:industries = My-TW-Coverage 公司報告的產業別(coverage_business.json),例如太陽能 "Solar"
        for ind in d.get("industries") or []:
            for c in sorted(k for k, v in biz.items() if v.get("industry") == ind):
                if c not in seen:
                    seen.add(c)
                    stocks.append((c, "My-TW-Coverage 產業 " + ind))
        for name in d.get("coverage") or []:
            for c in cov.get(name) or []:
                if c not in seen:
                    seen.add(c)
                    stocks.append((c, "My-TW-Coverage " + name))
        for c in rcodes.get(tid) or []:
            if c not in seen:
                seen.add(c)
                stocks.append((c, "雷達點名"))
        stocks = stocks[:cap]
        sig = {k: v for k, v in (hits.get(tid) or {}).items()}
        if disc.get(tid):
            sig["discovery"] = disc[tid]
        if flow.get(tid):
            sig["intl_flow"] = flow[tid]
        if sell.get(tid):
            sig["sellside"] = sell[tid]
        soc = social_signal(tid, d, [c for c, _ in stocks], social, st_soc, day_soc, names)
        if soc:
            sig["social"] = soc
        ug = [groups[g] for g in d.get("us_groups") or [] if g in groups]
        us_on = [g["g"] for g in ug if g.get("label") in ("共振", "美股升溫") or (g.get("pr_n30") or 0) >= 3]
        if us_on:
            sig["us"] = us_on
        up, dn, chip_on = tw_chip_signal([c for c, _ in stocks], base) if stocks else (0, 0, False)
        if chip_on:
            sig["tw_chip"] = ["同向 %d / 反向 %d" % (up, dn)]
        cands.append({"id": tid, "name": d["name"], "radar_terms": d.get("aliases") or [], "us_groups": d.get("us_groups") or [],
                      "dynamic": ({"created": d["dynamic"].get("created"), "method": d["dynamic"].get("method"),
                                   "stock_sources": d.get("stock_sources") or []} if d.get("dynamic") else None),
                      "coverage": d.get("coverage") or [], "baskets": d.get("baskets") or [], "extra": [str(c) for c in d.get("extra") or []],
                      "_auto_stocks": stocks,
                      "auto": {"signals": {k: sig[k][:6] for k, _ in SIGNALS if k in sig}, "heat": heat_of(sig)[0], "heat_groups": heat_of(sig)[1],
                               "max_ratio": ratio.get(tid), "tw_up": up, "tw_down": dn, "n_stocks": len(stocks),
                               "us": [[g["g"], g.get("pr_n30"), g.get("tr_cur"), g.get("label")] for g in ug]}})
    fixed = cfg.get("fixed") or []
    sp = os.path.join(base, AUTO_DIR, "auto_state.json")
    st = _read(sp, {}) or {}
    for tid, rec in st_soc.items():                       # social_signal 寫入的社群次數(同一份 state)
        if isinstance(rec, dict) and rec.get("social"):
            st.setdefault(tid, {})["social"] = rec["social"]
    day = (digest or {}).get("date")
    day = "%s-%s-%s" % (day[:4], day[4:6], day[6:]) if day and len(day) == 8 else asof.isoformat()
    chosen = [c for c in cands if c["id"] in fixed]
    chosen += lifecycle_select([c for c in cands if c["id"] not in fixed], st, day,
                               max(0, int(cfg.get("max_themes", 15)) - len(chosen)), base)
    # 連續天數(有雷達或美股訊號的日子)
    for c in cands:
        s = st.setdefault(c["id"], {"first": None, "days": []})
        s.setdefault("days", [])                            # 2026-12-08:社群訊號先建的紀錄只有 social(KeyError: 'days')
        s.setdefault("first", None)
        on = any(k in c["auto"]["signals"] for k in ("preferment", "surge", "dual", "new", "discovery", "intl_flow", "us",
                                                     "sellside", "social"))
        if on and day not in s["days"]:
            s["days"] = (s["days"] + [day])[-90:]
            s["first"] = s["first"] or day
        hh = s.setdefault("heat3", {})                      # 每天的熱度(3 類,生命週期的熱度趨勢用;2026-11-15 起)
        hh[day] = c["auto"]["heat"]
        for k in sorted(hh)[:-60]:
            del hh[k]
    for c in chosen:
        days = sorted(st.get(c["id"], {}).get("days") or [])
        streak, d0 = 0, dt.date.fromisoformat(day)
        while d0.isoformat() in days or (d0.weekday() >= 5 and streak):
            if d0.isoformat() in days:
                streak += 1
            d0 -= dt.timedelta(days=1)
        c["auto"]["streak_days"] = streak
        c["auto"]["first_seen"] = st.get(c["id"], {}).get("first")
        c["auto"]["heat_hist"] = sorted((st.get(c["id"], {}).get("heat3") or {}).items())[-20:]
        c["auto"]["days_on"] = len(st.get(c["id"], {}).get("days") or [])
        c["auto"]["selected"] = "固定" if c["id"] in fixed else ("動態" if c.get("dynamic") else "自動")
        lc = (st.get("_lifecycle") or {}).get("active", {}).get(c["id"]) or {}
        c["auto"]["promoted"] = lc.get("since")
        c["auto"]["is_new"] = bool(lc.get("since") and (dt.date.fromisoformat(day) - dt.date.fromisoformat(lc["since"])).days <= 3
                                   and lc.get("reason") == "promote")
        c["auto"]["dynamic"] = c.get("dynamic")
    os.makedirs(os.path.join(base, AUTO_DIR), exist_ok=True)
    _write(sp, st)
    meta = {"digest_date": day, "unmatched": unmatched[:40], "n_candidates": len(cands),
            "signals": [list(s) for s in SIGNALS], "heat_groups": [[g, n, list(k)] for g, n, k in HEAT_GROUPS]}
    return chosen, meta


# ------------------------------------------------------------------ AI 三句話草稿
SYSTEM = None


def load_prompt(base="."):
    p = os.path.join(base, "prompts", "theme_three_sentences.md")
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


NOTE_VERSION = "v4"           # 2026-11-09:片段排除通用詞與易誤配詞、加法說逐字稿片段 → 版本變了會重寫一次草稿
MAX_SNIPPETS = 8
# 通用詞(幾乎每家財報都有)與易誤配詞(coherent 常是一般英文「一致的」)不當作題材證據片段
SNIPPET_SKIP_WORDS = {"supply chain", "capacity", "yield", "memory", "data center", "datacenter", "capital expenditure",
                      "capex", "taiwan", "coherent", "lead time", "analog"}
THEME_CORE_WORDS = {"memory": ("memory",), "ai_server": ("data center", "datacenter")}   # 這些題材的核心詞,不排除


def us_snippets(theme, base=".", days=30, asof=None):
    """近 30 天財報新聞稿(us_pr 單日檔)中,詞屬於題材的美股詞組、或詞 / 片段含題材別名的片段;每家公司最多 2 段,最多 8 段"""
    import glob
    asof = asof or dt.date.today()
    groups = set(theme.get("us_groups") or [])
    import re
    pats = [re.compile(r"(?<![A-Za-z0-9])" + re.escape(a) + r"(?![A-Za-z0-9])", re.I)
            for a in theme.get("radar_terms") or [] if len(a) >= 3]       # 完整單字才算(避免 OCS 配到 focus)
    cutoff = (asof - dt.timedelta(days=days)).isoformat()
    # 題材自己的核心詞不算通用詞(例如記憶體題材的 memory、AI 伺服器題材的 data center)
    own = {a.lower() for a in theme.get("radar_terms") or []} | {str(theme.get("name") or "").lower()}
    own |= set(THEME_CORE_WORDS.get(theme.get("id"), ()))
    skip = SNIPPET_SKIP_WORDS - own
    out, per = [], {}
    for fn in sorted(glob.glob(os.path.join(base, "us_pr", "*.json")), reverse=True):
        date = os.path.basename(fn)[:-5]
        if date < cutoff:
            break
        d = _read(fn, {}) or {}
        terms = d.get("terms")
        for x in d.get("items") or []:
            for t, s in x.get("sn") or []:
                term = terms[t] if terms is not None and isinstance(t, int) else t
                g, _, w = str(term).partition("|")
                txt = str(s)
                if w.lower() in skip:
                    continue
                if g in groups or any(p.search(w) for p in pats):
                    if per.get(x["ticker"], 0) >= 2 or any(txt == o[2] for o in out):
                        continue
                    per[x["ticker"]] = per.get(x["ticker"], 0) + 1
                    out.append([date, x["ticker"], txt, w])
    # 法說逐字稿片段(us_transcripts/snippets_<季>.json,有就加;公司陳述 / 分析師問答)
    for fn in sorted(glob.glob(os.path.join(base, "us_transcripts", "snippets_*.json")), reverse=True)[:1]:
        q = os.path.basename(fn)[len("snippets_"):-5]
        for t, lst in ((_read(fn, {}) or {}).get("items") or {}).items():
            for term, txt in lst:
                g, _, w = str(term).partition("|")
                if w.lower() in skip or per.get(t, 0) >= 2:
                    continue
                if g in groups or any(p.search(w) for p in pats):
                    per[t] = per.get(t, 0) + 1
                    out.append(["法說 " + q, t, str(txt), w])
    # 公司分散:先每家 1 段,再補第 2 段
    first = [o for i, o in enumerate(out) if [p[1] for p in out].index(o[1]) == i]
    rest = [o for o in out if o not in first]
    return (first + rest)[:MAX_SNIPPETS]


def note_inputs(theme, names, base=".", asof=None):
    res = _read(os.path.join(base, "us_tw_resonance.json"), {}) or {}
    gs = [g for g in res.get("groups") or [] if g.get("g") in theme.get("us_groups") or []]
    snips = us_snippets(theme, base, asof=asof)
    return {"題材": theme["name"], "題材關鍵詞": (theme.get("radar_terms") or [])[:12],
            "雷達命中詞": theme.get("auto", {}).get("signals", {}),
            "美股詞組(近30天財報新聞稿提到的公司數與詞)": [[g["g"], g.get("pr_n30"), g.get("pr_terms"), g.get("pr_tickers", [])[:8]] for g in gs],
            "美股財報新聞稿片段(公司陳述,未經查證)": ["%s %s [%s]:%s" % (d, t, w, s) for d, t, s, w in snips],
            "台股個股": ["%s %s(%s)" % (c, names.get(c, ""), src) for c, src in theme.get("_auto_stocks") or []][:12]}


def valid_note(o):
    if not isinstance(o, dict):
        return None
    out = {}
    for k in ("who_pays", "bottleneck", "revenue_path", "segment"):
        v = str(o.get(k) or "").strip()[:80]
        if v:
            out[k] = v
    ch = o.get("chain")
    if isinstance(ch, list):
        out["chain"] = " → ".join(str(x).strip()[:20] for x in ch[:10] if str(x).strip())
    elif isinstance(ch, str):
        out["chain"] = ch.strip()[:200]
    txt = json.dumps(out, ensure_ascii=False)
    if any(w in txt for w in FORBIDDEN) or not out.get("who_pays"):
        return None
    return out


def draft_notes(themes, names, base=".", asof=None, chain=None, max_calls=15):
    """→ {theme_id: note};快取 theme_page/ai_notes.json;沒有 AI 金鑰時只回傳快取"""
    asof = asof or dt.date.today()
    cp = os.path.join(base, AUTO_DIR, "ai_notes.json")
    cache = _read(cp, {}) or {}
    prompt = load_prompt(base)
    if chain is None:
        try:
            import llm_client
            chain = llm_client.LLMChain()
        except Exception:
            chain = None
    calls = 0
    for th in themes:
        inp = note_inputs(th, names, base, asof)
        key = {"v": NOTE_VERSION, "題材": inp["題材"], "台股個股": inp["台股個股"],
               "片段公司": sorted({x.split(" ")[1] for x in inp["美股財報新聞稿片段(公司陳述,未經查證)"]})}
        h = hashlib.sha1(json.dumps(key, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]
        old = cache.get(th["id"])
        fresh = old and old.get("hash") == h and (asof - dt.date.fromisoformat(old["date"])).days < AI_REFRESH_DAYS
        if fresh or not prompt or chain is None or not getattr(chain, "available", None) or calls >= max_calls:
            continue
        calls += 1
        out, provider = chain.ask_json(prompt, json.dumps(inp, ensure_ascii=False))
        note = valid_note(out)
        if note:
            cache[th["id"]] = dict(note, date=asof.isoformat(), hash=h, provider=provider)
    os.makedirs(os.path.join(base, AUTO_DIR), exist_ok=True)
    _write(cp, cache)
    return {k: v for k, v in cache.items() if k in {t["id"] for t in themes}}


# ------------------------------------------------------------------ 個股在題材鏈條中的位置(AI 草稿,2026-11-12)
ROLE_VERSION = "r2"           # 2026-11-12:r1 憑公司名稱猜,錯誤多 → 改為只依 My-TW-Coverage 業務簡介判斷
ROLE_POS = ("上游", "中游", "下游", "周邊", "未判斷")


def valid_roles(o, codes):
    """→ {code: {pos, link, what, core}};只收輸入裡的代號、固定的 pos,含禁用字的整筆丟掉"""
    rows = (o or {}).get("stocks") if isinstance(o, dict) else None
    out = {}
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        c = str(r.get("code") or "").strip()
        pos = str(r.get("pos") or "").strip()
        if c not in codes or pos not in ROLE_POS:
            continue
        x = {"pos": pos, "link": str(r.get("link") or "").strip()[:20], "what": str(r.get("what") or "").strip()[:24],
             "core": bool(r.get("core")) and pos != "未判斷"}
        if any(w in x["link"] + x["what"] for w in FORBIDDEN) or re.search(r"\d+(\.\d+)?\s*%", x["what"]):
            continue
        out[c] = x
    return out


def draft_roles(themes, names, notes, cov_seg=None, base=".", asof=None, chain=None, max_calls=15, pause=20.0, log=None):
    """themes:select_themes 的題材(含 _auto_stocks);notes:{tid: 三句話(含 chain / bottleneck)};
    cov_seg:{tid: {code: My-TW-Coverage 分段}} → {tid: {"date", "provider", "roles": {code: {...}}}};快取 theme_page/ai_roles.json"""
    asof = asof or dt.date.today()
    cp = os.path.join(base, AUTO_DIR, "ai_roles.json")
    cache = {k: v for k, v in (_read(cp, {}) or {}).items() if v.get("v") == ROLE_VERSION}   # 舊版(r1 憑名稱猜)一律丟掉
    try:
        with open(os.path.join(base, "prompts", "theme_stock_roles.md"), encoding="utf-8") as f:
            prompt = f.read()
    except OSError:
        prompt = None
    if chain is None:
        try:
            import llm_client
            chain = llm_client.LLMChain()
        except Exception:
            chain = None
    calls, biz = 0, None
    for th in themes:
        codes = [c for c, _ in th.get("_auto_stocks") or []]
        if not codes:
            continue
        n = (notes or {}).get(th["id"]) or {}
        seg = (cov_seg or {}).get(th["id"]) or {}
        biz = _read(os.path.join(base, "coverage_business.json"), {}) if biz is None else biz
        bs = (biz or {}).get("stocks") or {}
        known = [c for c in codes if (bs.get(c) or {}).get("biz")]          # 沒有業務簡介 → 不交給 AI,顯示「未判斷」
        if not known:
            continue
        inp = {"題材": th["name"], "題材關鍵詞": (th.get("radar_terms") or [])[:12],
               "資金下流鏈條": n.get("chain") or "資料不足", "bottleneck": n.get("bottleneck") or "",
               "台股個股": [{"code": c, "name": names.get(c, "") or bs[c].get("name", ""), "產業": bs[c].get("industry", ""),
                            "業務簡介": bs[c]["biz"][:120], "供應鏈位置": bs[c].get("supply", "")[:90],
                            "My-TW-Coverage 題材分段": seg.get(c, "")} for c in known]}
        h = hashlib.sha1(json.dumps({"v": ROLE_VERSION, "in": inp}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]
        old = cache.get(th["id"])
        fresh = old and old.get("hash") == h and (asof - dt.date.fromisoformat(old["date"])).days < AI_REFRESH_DAYS
        if fresh or not prompt or chain is None or not getattr(chain, "available", None) or calls >= max_calls:
            continue
        if pause:
            time.sleep(pause)          # Groq 每分鐘 8,000 tokens;個股業務簡介讓輸入變長,間隔避免整個 provider 被標成失敗
        calls += 1
        out, provider = chain.ask_json(prompt, json.dumps(inp, ensure_ascii=False))
        roles = valid_roles(out, set(known))
        if roles:
            cache[th["id"]] = {"v": ROLE_VERSION, "date": asof.isoformat(), "hash": h, "provider": provider, "roles": roles}
        if log is not None:
            log.append([th["id"], provider, len(roles), len(known)])
    if log is not None and chain is not None and getattr(chain, "log", None):
        log.append(["_llm"] + list(chain.log)[-8:])
    os.makedirs(os.path.join(base, AUTO_DIR), exist_ok=True)
    _write(cp, cache)
    return {k: v for k, v in cache.items() if k in {t["id"] for t in themes}}


# ------------------------------------------------------------------ 系統預設認錯條件
DEFAULT_KILL = [("月營收年增率連續 2 個月 < 0", "rev_yoy_neg", 2, "每月 10 日後"),
                ("毛利率連續 2 季下降", "gm_down", 2, "每季財報後")]


def auto_kill(tiers_by_code, base=".", asof=None):
    """tiers_by_code: {code: 機械分層}。第一次進入「已證明 / 開始出現」→ 建立版本 0 兩條(只新增,不修改舊列)"""
    asof = asof or dt.date.today()
    p = os.path.join(base, AUTO_DIR, "kill_auto.json")
    rows = _read(p, []) or []
    have = {str(r["code"]) for r in rows}
    for code, tier in sorted(tiers_by_code.items()):
        if tier in ("已證明", "開始出現") and code not in have:
            for i, (cond, metric, th, check) in enumerate(DEFAULT_KILL, 1):
                rows.append({"code": code, "version": 0, "idx": i, "created": asof.isoformat(), "condition": cond,
                             "metric": metric, "threshold": th, "check": check, "mode": "自動", "source": "系統預設"})
            have.add(code)
    os.makedirs(os.path.join(base, AUTO_DIR), exist_ok=True)
    _write(p, rows)
    return rows


# ------------------------------------------------------------------ 題材層級退場警示(2026-11-12)
# 個股認錯條件只看基本面;題材交易常是題材先退燒。三條系統預設(版本 0,只新增不修改),門檻登記後不看結果調整。
THEME_EXIT = [
    ("heat_fall", "熱度(雷達 / 美股 / 台股籌碼 3 類)連續 5 天沒有增加,且 5 天內合計減少", "近 6 天熱度紀錄", 5),
    ("below20", "題材股超過半數跌破 20 日均線", "站上 20 日均線的個股比例 < 50%", 0.5),
    ("crowd", "題材股融資張數分位(各自和自己歷史比的中位數)≥ 90", "融資張數分位中位數", 90),
]


def theme_exit(tid, auto, lc, base=".", asof=None):
    """→ {"version": 0, "source": "系統預設", "created", "conds": [{key, condition, check, status, value, since}], "triggered"}
    status:triggered / not_triggered / insufficient;since = 這次連續觸發的第一天(theme_page/theme_exit_state.json)"""
    asof = asof or dt.date.today()
    p = os.path.join(base, AUTO_DIR, "theme_exit_state.json")
    st = _read(p, {}) or {}
    me = st.setdefault(tid, {"created": asof.isoformat(), "since": {}})
    lc = lc or {}
    conds = []
    for key, cond, check, th in THEME_EXIT:
        val, status = None, "insufficient"
        if key == "heat_fall":
            hh = [h for _, h in (auto or {}).get("heat_hist") or []][-(th + 1):]
            if len(hh) >= th + 1:
                val = hh
                status = "triggered" if all(b <= a for a, b in zip(hh, hh[1:])) and hh[-1] < hh[0] else "not_triggered"
        elif key == "below20":
            if lc.get("above20") is not None:
                val = lc["above20"]
                status = "triggered" if val < th else "not_triggered"
        elif key == "crowd":
            if lc.get("crowd_pctile") is not None:
                val = lc["crowd_pctile"]
                status = "triggered" if val >= th else "not_triggered"
        if status == "triggered":
            me["since"].setdefault(key, asof.isoformat())
        elif status == "not_triggered":
            me["since"].pop(key, None)
        conds.append({"key": key, "condition": cond, "check": check, "status": status, "value": val,
                      "since": me["since"].get(key) if status == "triggered" else None})
    os.makedirs(os.path.join(base, AUTO_DIR), exist_ok=True)
    _write(p, st)
    return {"version": 0, "source": "系統預設", "created": me["created"], "conds": conds,
            "triggered": sum(1 for c in conds if c["status"] == "triggered")}


# ------------------------------------------------------------------ 題材生命週期(描述用,不是買賣訊號)
LIFECYCLE_CFG = {
    "note": "門檻為未經驗證的描述用預設值;登記後不得看結果調整。階段只描述題材目前的狀態,不是買賣訊號",
    "early_max_days": 10,           # 雷達出現 ≤ 10 天
    "early_max_ret": 0.10,          # 且自第一次出現以來等權報酬 < +10%
    "crowd_pctile": 90,             # 題材個股「融資張數歷史分位」的中位數 ≥ 90 → 擁擠(2026-11-12 改為等權、不含股價)
    "crowd_near_high": 0.60,        # 或 ≥ 60% 個股距一年高點 < 10% 且近 20 日等權報酬 ≥ +20%
    "crowd_ret20": 0.20,
    "cool_heat_drop": 1.0,          # 熱度(3 類)比前 5 天平均少 ≥ 1(2026-11-15 起熱度改 3 類,這個門檻沒動)
    "cool_above20": 0.40,           # 且站上 20 日均線的個股 < 40% → 降溫
    "pullback_above20": 0.40,       # 訊號沒有減少,但站上 20 日均線的個股 < 40% 且近 20 日等權報酬 < 0 → 回檔中
    "min_stocks": 3,                # 有價格資料的個股 < 3 檔 → 不判斷
    "rel_pp": 3.0,                  # 近 20 日題材等權報酬 − 基準 ≥ +3 點 → 抗跌 / 較強;≤ −3 點 → 較弱(2026-11-12;11-15 基準改全部題材股等權)
}
STAGES = {"萌芽": "雷達剛出現不久、題材股還沒明顯上漲",
          "發酵": "訊號持續出現,題材股開始反應",
          "擁擠": "多數題材股的融資張數在自己歷史高檔,或多數題材股貼近一年高點且近期漲幅大",
          "降溫": "訊號來源減少,且多數題材股跌破 20 日均線",
          "回檔中": "訊號仍在,但多數題材股跌破 20 日均線、近 20 日下跌",
          "資料不足": "有價格資料的個股太少,不判斷"}


def _close_on_or_after(rows, d):
    for dd, c in rows:
        if dd >= d and c:
            return c
    return None


def lifecycle(auto, px_by_code, idx_px, crowd_pctile=None, tracking_start=None, cfg=LIFECYCLE_CFG, ref_px=None, bench="加權指數"):
    """auto:select_themes 的 auto 欄位;px_by_code:{代號: [(date, close)]}(依日期);idx_px:[(date, close)]
    → 各項描述指標 + 階段(依 LIFECYCLE_CFG 固定門檻)"""
    first = auto.get("first_seen")
    rows = {c: [(d, v) for d, v in px if v] for c, px in px_by_code.items()}
    rows = {c: r for c, r in rows.items() if len(r) >= 21}
    out = {"first_seen": first, "days_on": auto.get("days_on"), "streak": auto.get("streak_days"),
           "n_px": len(rows), "crowd_pctile": crowd_pctile}
    if len(rows) < cfg["min_stocks"]:
        out["stage"] = "資料不足"
        return out
    fd = dt.date.fromisoformat(first) if first else None
    r_first, r20, above, near, gaps = [], [], [], [], []
    for c, r in rows.items():
        last = r[-1][1]
        if fd:
            b = _close_on_or_after(r, fd)
            if b:
                r_first.append(last / b - 1)
        r20.append(last / r[-21][1] - 1)
        ma20 = sum(v for _, v in r[-20:]) / 20
        above.append(last > ma20)
        hi = max(v for _, v in r[-250:])
        g = 1 - last / hi
        gaps.append(g)
        near.append(g < 0.10)
    avg = lambda xs: sum(xs) / len(xs) if xs else None
    out.update(ret_since_first=avg(r_first), ret20=avg(r20), above20=avg([1.0 if x else 0.0 for x in above]),
               near_high=avg([1.0 if x else 0.0 for x in near]), avg_gap=avg(gaps))
    ip = [(d, v) for d, v in idx_px if v]
    if len(ip) >= 21:
        out["idx_ret20"] = ip[-1][1] / ip[-21][1] - 1
        if fd:
            b = _close_on_or_after(ip, fd)
            out["idx_since_first"] = ip[-1][1] / b - 1 if b else None
    # 相對強弱(百分點):大跌時用來分辨哪些題材比較抗跌。
    # 2026-11-15 審查 Q3:idx_px 改傳「全部題材股等權」(bench);加權指數改放 ref_px,只輸出 taiex_ret20 當參考
    out["bench"] = bench
    rp = [(d, v) for d, v in ref_px or [] if v]
    if len(rp) >= 21:
        out["taiex_ret20"] = round(rp[-1][1] / rp[-21][1] - 1, 4)
    if out.get("idx_ret20") is not None:
        out["rel20"] = round((out["ret20"] - out["idx_ret20"]) * 100, 1)   # 先四捨五入再比門檻,畫面上的數字與標籤一致
        out["rel_label"] = ("抗跌" if out["idx_ret20"] < 0 else "較強") if out["rel20"] >= cfg["rel_pp"] else \
            ("較弱" if out["rel20"] <= -cfg["rel_pp"] else "同步")
    if out.get("idx_since_first") is not None and out.get("ret_since_first") is not None:
        out["rel_since_first"] = (out["ret_since_first"] - out["idx_since_first"]) * 100
    hh = [h for _, h in auto.get("heat_hist") or []]
    out["heat_now"] = auto.get("heat")
    out["heat_prev5"] = avg(hh[-6:-1]) if len(hh) >= 2 else None
    out["heat_trend"] = None if out["heat_prev5"] is None else out["heat_now"] - out["heat_prev5"]
    # 階段(依序判斷)
    crowded = (crowd_pctile is not None and crowd_pctile >= cfg["crowd_pctile"]) or \
              (out["near_high"] >= cfg["crowd_near_high"] and out["ret20"] >= cfg["crowd_ret20"])
    cooling = out["heat_trend"] is not None and out["heat_trend"] <= -cfg["cool_heat_drop"] and out["above20"] < cfg["cool_above20"]
    # 追蹤開始那天就已經出現的題材,「第一次出現」不是題材真正的起點 → 不判萌芽
    new_theme = bool(first and tracking_start and first > tracking_start)
    out["since_tracking_start"] = not new_theme
    early = new_theme and (out["days_on"] or 0) <= cfg["early_max_days"] and \
        (out["ret_since_first"] is None or out["ret_since_first"] < cfg["early_max_ret"])
    pulling = out["above20"] < cfg["pullback_above20"] and out["ret20"] < 0
    out["stage"] = "擁擠" if crowded else "降溫" if cooling else "萌芽" if early else "回檔中" if pulling else "發酵"
    out["why"] = STAGES[out["stage"]]
    for k in ("ret_since_first", "ret20", "above20", "near_high", "avg_gap", "idx_ret20", "idx_since_first", "heat_prev5", "heat_trend",
              "rel20", "rel_since_first"):
        if isinstance(out.get(k), float):
            out[k] = round(out[k], 4)
    return out
