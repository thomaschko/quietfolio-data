# -*- coding: utf-8 -*-
"""動態題材池 v2026-12-03-dyn —— 趨勢題材頁不再只從固定 20 個題材挑(2026-12-03 使用者核准)。

一、收集候選詞(每個詞記錄來自哪些「獨立來源類別」)
  雷達(radar):daily_digest 的 B 發酵前、D 暴增、D2 surge/new、G 雙邊確認、E 新題材(同一份摘要算一類,延續 2026-11-15 審查 T1)
  主動發現(discovery):theme_tracker.json(23 源跨源 + AI 語意萃取的連續追蹤)、gemini_search_candidates.json(Gemini 上網搜尋;2 天內才採用)
二、對不到固定題材的詞 → 歸群成新題材
  有 LLM(llm_client:Gemini → Groq → OpenRouter)→ 請模型只用給定的詞分群、命名、剔除人名 / 時間 / 總經 / 單一公司名;
  沒有 LLM 或失敗 → 依點名個股重疊(Jaccard ≥ 0.5)分群,以出現最多的詞命名。
  與既有動態題材的詞有重疊 → 視為同一題材(別名累加)。
三、個股(依可信度):My-TW-Coverage 題材頁 → 至少 2 個不同來源點名 → LLM 建議且 My-TW-Coverage 公司業務描述含題材詞;< 4 檔不成立。
輸出 theme_auto_dynamic.json(題材候選);上下頁由 theme_auto.select_themes 依門檻決定。
使用者覆寫:theme_dynamic_overrides.json(block 不採用的題材 id 或名稱、rename、merge)。
只描述,不構成買賣建議;自動歸群需人工核對。
"""
import datetime as dt
import hashlib
import json
import os
import re
import sys

VERSION = "v2026-12-03-dyn"
OUT = "theme_auto_dynamic.json"
OVERRIDES = "theme_dynamic_overrides.json"
POOL_DAYS = 3                  # 歸群用最近幾天的候選詞
KEEP_DAYS = 30                 # 動態題材多久沒有任何詞出現就從候選表移除(上下頁另由 theme_auto 決定)
MIN_STOCKS = 4
MAX_CODES = 12
GEMINI_FRESH_DAYS = 2
STOP_RE = re.compile(r"^(第[一二三四]季|[0-9]+年|[0-9]+月|今年|明年|去年|上半年|下半年|美國|中國|台灣|日本|韓國|歐洲|川普|"
                     r"巴菲特|波克夏|聯準會|Fed|升息|降息|通膨|關稅|財報|法說會?|營收|股價|股東會|除息|ETF|"
                     r"調漲|漲價|降價|擴產|併購|供應鏈|缺貨|訂單|產能|出貨|需求|庫存|AI|半導體|科技股|GTC|CES|Computex)$", re.I)


def _read(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(p, obj):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def slug(name, taken):
    base = "dyn_" + (re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "t")
    if not re.search(r"[a-z0-9]", name.lower()):
        base = "dyn_" + hashlib.md5(name.encode("utf-8")).hexdigest()[:8]      # 純中文名:用固定雜湊(hash() 每次執行不同)
    s, i = base[:40], 2
    while s in taken:
        s, i = f"{base[:36]}_{i}", i + 1
    return s


# ------------------------------------------------------------------ 一、收集
def collect_terms(base=".", today=None):
    """→ {詞: {"families": set, "sources": set, "codes": [..], "signals": [..]}}"""
    today = today or dt.date.today()
    pool = {}

    def add(term, fam, sig, codes=(), sources=()):
        t = str(term or "").strip()
        if not t or len(t) < 2 or STOP_RE.match(t) or t in names:
            return
        x = pool.setdefault(t, {"families": set(), "sources": set(), "codes": [], "signals": []})
        x["families"].add(fam)
        x["signals"].append(sig)
        x["sources"] |= set(sources or [])
        x["codes"] += [str(c) for c in codes or [] if c and str(c) not in x["codes"]]
    # 公司簡稱本身不是題材(2026-12-03 實測:旺宏、南亞科被當成新詞)
    names = {v.get("name") for v in ((_read(os.path.join(base, "coverage_business.json"), {}) or {}).get("stocks") or {}).values()}
    dg = _read(os.path.join(base, "daily_digest.json"), {}) or {}
    for x in dg.get("B_preferment_themes") or []:
        add(x.get("theme"), "radar", "發酵前", x.get("codes"), ["wiki"])
    for x in dg.get("D_surge_themes") or []:
        add(x.get("theme"), "radar", "關鍵字暴增", x.get("codes"), ["cnyes"])
    for x in dg.get("D2_term_heat") or []:
        if x.get("status") in ("surge", "new"):
            add(x.get("term"), "radar", "Google News 術語熱度", x.get("codes"), ["google_news"])
    for x in dg.get("G_cross_confirmed") or []:
        if x.get("dual_confirmed"):
            add(x.get("theme"), "radar", "雙邊確認", x.get("codes"))
    for x in dg.get("E_new_candidates") or []:
        add(x.get("term"), "radar", "新題材候選", x.get("stocks"), x.get("sources"))
    tr = _read(os.path.join(base, "theme_tracker.json"), {}) or {}
    for x in (tr.get("ongoing") or []) + (tr.get("first_seen") or []):
        ai = x.get("method") in ("ai", "gemini") or bool(x.get("confidence"))
        if ai or (int(x.get("streak_days") or 0) >= 2 and len(x.get("sources") or []) >= 3):
            add(x.get("term"), "discovery", "題材追蹤 %s 天" % (x.get("streak_days") or 1), x.get("stocks"), x.get("sources"))
    gm = _read(os.path.join(base, "gemini_search_candidates.json"), {}) or {}
    try:
        fresh = (today - dt.date.fromisoformat(str(gm.get("generated_at") or "")[:10])).days <= GEMINI_FRESH_DAYS
    except ValueError:
        fresh = False
    if fresh:
        for x in gm.get("candidates") or []:
            add(x.get("term") or x.get("keyword"), "discovery", "Gemini 主動搜尋", x.get("stocks") or x.get("codes"), ["gemini_search"])
    return pool


# ------------------------------------------------------------------ 二、歸群
CLUSTER_SYSTEM = (
    "你是台股產業研究助理。輸入是今天各來源出現的候選詞(含點名的台股代號)。"
    "請只使用輸入裡的詞,把屬於同一個『產業 / 技術 / 產品』投資題材的詞分成一群,並給題材一個簡短中文名稱。"
    "剔除:人名、公司名本身、時間詞、總體經濟詞、市場行情詞、太泛的詞(例如 AI、半導體、需求)。"
    "每群另外可建議最多 8 個與該題材直接相關的台股代號(4 碼,只能是你有把握的)。"
    "如果一群詞其實屬於『既有題材』清單中的某一個,existing 填那個題材的 id(這些詞會併入既有題材);是全新題材才填 null。"
    '只輸出 JSON:{"themes":[{"name":"題材名","terms":["詞",...],"codes":["1234",...],"existing":"id 或 null"}]}。不要給買賣建議。')


def cluster_llm(terms, llm, existing=None):
    if llm is None or not getattr(llm, "available", None):
        return None
    lines = [f"{t}|{','.join(v['codes'][:6])}|{'+'.join(sorted(v['families']))}" for t, v in terms.items()]
    ex = "\n".join(f"{k}: {v}" for k, v in (existing or {}).items())
    out, _ = llm.ask_json(CLUSTER_SYSTEM, ("既有題材(id: 名稱)\n" + ex + "\n\n" if ex else "") +
                          "詞|點名代號|來源類別\n" + "\n".join(lines[:150]))
    if not isinstance(out, dict):
        return None
    res = []
    for th in out.get("themes") or []:
        ts = [t for t in th.get("terms") or [] if t in terms]           # 只接受輸入裡的詞
        name = str(th.get("name") or "").strip()[:20]
        if ts and name:
            exid = th.get("existing")
            res.append({"name": name, "terms": ts, "existing": exid if exid in (existing or {}) else None,
                        "llm_codes": [c for c in th.get("codes") or [] if re.fullmatch(r"[1-9]\d{3}", str(c))][:8]})
    return res


def cluster_fallback(terms):
    """點名個股重疊(Jaccard ≥ 0.5)→ 同群;以來源數最多的詞命名"""
    ts = [t for t, v in terms.items() if len(v["codes"]) >= 2]
    parent = {t: t for t in ts}

    def f(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i, a in enumerate(ts):
        for b in ts[i + 1:]:
            A, B = set(terms[a]["codes"]), set(terms[b]["codes"])
            if len(A & B) / len(A | B) >= 0.5:
                parent[f(a)] = f(b)
    groups = {}
    for t in ts:
        groups.setdefault(f(t), []).append(t)
    res = []
    for g in groups.values():
        g.sort(key=lambda t: (-len(terms[t]["sources"]), -len(terms[t]["codes"]), t))
        res.append({"name": g[0], "terms": g, "llm_codes": []})
    return res


# ------------------------------------------------------------------ 三、個股
def map_stocks(cl, terms, base=".", coverage_lookup=None):
    """→ [(code, 來源說明)]"""
    biz = (_read(os.path.join(base, "coverage_business.json"), {}) or {}).get("stocks") or {}
    out, seen = [], set()

    def put(c, why):
        if c not in seen and re.fullmatch(r"[1-9]\d{3}", c):
            seen.add(c)
            out.append((c, why))
    if coverage_lookup:
        for q in [cl["name"]] + cl["terms"][:3]:
            try:
                got = coverage_lookup(q) or []
            except Exception:      # noqa: BLE001
                got = []
            for c in got:
                put(str(c), "My-TW-Coverage " + q)
            if got:
                break
    cnt = {}
    for t in cl["terms"]:
        for c in terms[t]["codes"]:
            # 證據 = 不同來源 + 群內不同詞(同一檔被 2 個詞或 2 個來源點名才採用)
            cnt.setdefault(c, set()).update(set(terms[t]["sources"] or ()) | {"詞:" + t})
    for c, srcs in sorted(cnt.items(), key=lambda x: -len(x[1])):
        if len(srcs) >= 2:
            put(c, "%d 個來源 / 詞點名" % len(srcs))
    words = [cl["name"]] + cl["terms"]
    for c in cl.get("llm_codes") or []:
        b = biz.get(c) or {}
        txt = (b.get("biz") or "") + (b.get("supply") or "")
        if any(w in txt for w in words if len(w) >= 2):
            put(c, "AI 建議(My-TW-Coverage 業務描述有提到)")
    return out[:MAX_CODES]


# ------------------------------------------------------------------ 主流程
def run(base=".", today=None, llm=None, coverage_lookup=None, static_match=None, existing=None):
    """static_match(term) → 對到的固定題材 id 列表(theme_auto.match_terms 包一層)"""
    today = today or dt.date.today()
    print(f"[dyn] {VERSION}")
    ov = _read(os.path.join(base, OVERRIDES), {}) or {}
    block = set(ov.get("block") or [])
    doc = _read(os.path.join(base, OUT), {"themes": {}, "pool": {}}) or {"themes": {}, "pool": {}}
    terms = collect_terms(base, today)
    unmatched = {t: v for t, v in terms.items() if not (static_match and static_match(t))}
    # 候選詞池:保留最近 POOL_DAYS 天(歸群用)
    pool = doc.setdefault("pool", {})
    pool[today.isoformat()] = {t: {"families": sorted(v["families"]), "sources": sorted(v["sources"]), "codes": v["codes"],
                                   "signals": v["signals"]} for t, v in unmatched.items()}
    for d in sorted(pool)[:-POOL_DAYS]:
        del pool[d]
    merged = {}
    for d in sorted(pool):
        for t, v in pool[d].items():
            x = merged.setdefault(t, {"families": set(), "sources": set(), "codes": []})
            x["families"] |= set(v["families"])
            x["sources"] |= set(v["sources"])
            x["codes"] += [c for c in v["codes"] if c not in x["codes"]]
    method, clusters = "llm", cluster_llm(merged, llm, existing)
    if clusters is None:
        method, clusters = "fallback", cluster_fallback(merged)
    themes = doc.setdefault("themes", {})
    alias_owner = {a: tid for tid, th in themes.items() for a in th.get("aliases") or []}
    created, updated, rejected = [], [], []
    # 2026-12-03 實測:LLM 歸出的群多半屬於既有題材(Blackwell → AI 伺服器、CDU → 液冷)→ 併入既有題材的別名(當天起算訊號)
    ext = doc.setdefault("alias_ext", {})
    for cl in clusters:
        if cl["name"] in block:
            continue
        if cl.get("existing"):
            e = ext.setdefault(cl["existing"], {})
            for t in cl["terms"]:
                e[t] = today.isoformat()
            updated.append(cl["existing"] + "(既有題材加詞)")
            continue
        owner = next((alias_owner[t] for t in cl["terms"] if t in alias_owner), None)
        owner = (ov.get("merge") or {}).get(owner, owner)
        stocks = map_stocks(cl, merged, base, coverage_lookup)
        if owner and owner in themes:
            th = themes[owner]
            th["aliases"] = list(dict.fromkeys(th["aliases"] + cl["terms"]))[:20]
            if len(stocks) >= len(th.get("extra") or []):
                th["extra"], th["stock_sources"] = [c for c, _ in stocks], [w for _, w in stocks]
            th["last_seen"] = today.isoformat()
            updated.append(owner)
            continue
        if len(stocks) < MIN_STOCKS:
            rejected.append({"name": cl["name"], "terms": cl["terms"][:8], "stocks": stocks, "llm_codes": cl.get("llm_codes")})
            continue
        tid = slug(cl["name"], set(themes))
        if tid in block:
            continue
        themes[tid] = {"name": (ov.get("rename") or {}).get(tid, cl["name"]), "aliases": cl["terms"][:20],
                       "coverage": [], "baskets": [], "us_groups": [], "extra": [c for c, _ in stocks],
                       "stock_sources": [w for _, w in stocks],
                       "dynamic": {"created": today.isoformat(), "method": method, "version": VERSION}, "last_seen": today.isoformat()}
        for a in cl["terms"]:
            alias_owner[a] = tid
        created.append(tid)
    for sid in list(ext):                         # 既有題材的延伸別名:30 天沒再出現就移除
        ext[sid] = {t: d for t, d in ext[sid].items() if (today - dt.date.fromisoformat(d)).days <= KEEP_DAYS}
        if not ext[sid]:
            del ext[sid]
    for tid in [t for t, th in themes.items() if t in block or
                (today - dt.date.fromisoformat(th.get("last_seen") or today.isoformat())).days > KEEP_DAYS]:
        del themes[tid]
    doc.update({"version": VERSION, "generated": today.isoformat(), "method": method,
                "notes": ["自動歸群,需人工核對;覆寫請改 theme_dynamic_overrides.json(block / rename / merge)",
                          "上下頁門檻由 theme_auto.py 決定;只描述,不構成買賣建議"],
                "log": (doc.get("log") or [])[-60:] + [{"date": today.isoformat(), "method": method, "n_terms": len(merged),
                                                       "created": created, "updated": updated, "rejected": rejected[:20]}]})
    _write(os.path.join(base, OUT), doc)
    print(f"[dyn] 候選詞 {len(terms)}(對不到固定題材 {len(unmatched)})、歸群 {method} {len(clusters)} 群、"
          f"新建 {created}、更新 {updated}、動態候選共 {len(themes)}")
    for r in rejected:
        print(f"  個股不足 {MIN_STOCKS} 檔未成立:{r['name']} 詞 {r['terms']} 個股 {r['stocks']} AI 建議 {r['llm_codes']}")
    return doc


if __name__ == "__main__":
    import theme_auto as A
    import llm_client as L
    try:
        import tw_coverage_lookup as TC
        cov = lambda q: (TC.lookup_theme(q) or {}).get("codes") or []      # noqa: E731
    except Exception:      # noqa: BLE001
        cov = None
    tmap = (_read("theme_auto_map.json", {}) or {}).get("themes") or {}
    run(".", llm=L.LLMChain(), coverage_lookup=cov, static_match=lambda t: A.match_terms(t, tmap),
        existing={k: v["name"] for k, v in tmap.items()})
    sys.exit(0)
