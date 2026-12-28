# -*- coding: utf-8 -*-
"""
============================================================
daily_digest.py — 每日摘要整合器
============================================================
把所有偵測源的輸出整合成一份「每天早上快速掃過」的摘要。

輸入(各源產出,存在才讀,缺了不報錯):
  event_theme_raw.json     src1鉅亨暴增 + src2 MOPS + src3維基未發酵
  new_theme_candidates.json src4 新題材發現
  broker_coverage.json     src5 券商覆蓋率暴增(GAS產出,或Drive同步)

核心設計:以「個股」為中心做交叉聚合。
  同一檔股票被越多源命中 → 訊號越強(multi-source resonance)。
  這是整套系統的價值所在:單源易雜訊,多源共振才是高品質訊號。

輸出:daily_digest.json —— 分區呈現:
  A. 多源共振個股(被2+源命中,最高優先)
  B. 未發酵題材(src3維基,發酵前緣)
  C. 券商覆蓋暴增(src5,機構領先)
  D. 熱度暴增題材(src1)
  E. 新題材候選(src4,參考)
  I. 建議加入 watchlist(watchlist_suggester.py,人工升格)
============================================================
"""

import json
import re
import os
import datetime as dt
from collections import defaultdict


# method現在可能是 search/ai/jieba 或組合(如"search+ai"),依「有幾個獨立來源背書」評分
# 2026-10-15:從 build_digest 抽成模組層函式,watchlist_suggester.py 共用同一套判定
def _method_score(m):
    m = m or "jieba"
    n_sources = m.count("+") + 1
    has_search = "search" in m
    has_ai = "ai" in m
    if has_search and has_ai: return (0, -n_sources)  # 主動搜尋+AI萃取都找到,最可信
    if has_search: return (1, -n_sources)
    if has_ai: return (2, -n_sources)
    return (3, -n_sources)  # 純jieba


# 法說關鍵詞 → 你的中文題材對應橋(讓國際訊號對到台股題材)
# 2026-10-15:從 build_digest 抽成模組層常數,watchlist_suggester.py 會 import 檢查英文詞有無對應
KW_TO_THEME = {
    "HBM": "HBM", "HBM4": "HBM", "base die": "HBM", "custom HBM": "HBM",
    "DRAM": "記憶體", "LPDDR": "記憶體", "NAND": "NAND", "memory": "記憶體",
    "CoWoS": "CoWoS", "SoIC": "先進封裝", "advanced packaging": "先進封裝",
    "glass substrate": "玻璃基板", "interposer": "先進封裝",
    "CPO": "CPO", "co-packaged": "CPO", "silicon photonics": "矽光子",
    "800V": "HVDC", "HVDC": "HVDC", "liquid cooling": "液冷",
    "immersion": "浸沒式散熱", "power shelf": "HVDC",
    "Vera Rubin": "CoWoS", "Rubin": "CoWoS",  # Rubin平台帶動先進封裝
    # 光通訊/CPO(對應 LITE/COHR/AAOI 及你的CPO研究)
    "optical": "光通訊", "photonics": "矽光子", "laser": "光通訊",
    "transceiver": "光通訊", "EML": "光通訊", "InP": "磷化銦",
    "indium phosphide": "磷化銦", "800G": "光通訊", "1.6T": "光通訊",
    "LPO": "CPO", "optical engine": "CPO",
    # AI語意版(Gemini)新發現題材對應 2026-09-09
    "High-NA": "High-NA EUV", "EUV": "High-NA EUV", "lithography": "微影設備",
    "passive component": "被動元件", "MLCC": "MLCC", "glass fiber": "玻纖布",
    "XPU": "XPU", "custom silicon": "客製化晶片", "custom ASIC": "客製化晶片",
    "satellite": "衛星通訊", "LEO": "低軌衛星頻譜",
    "drone": "無人機", "counter-drone": "反無人機",
    "smart glasses": "智慧眼鏡", "AR": "AR光學", "waveguide": "波導技術",
    "agentic": "代理式AI", "edge computing": "邊緣運算", "on-device": "端側模型",
    # 2026-10-12:investor day 常見詞(investor_events.py EXTRA_KEYWORDS),只對到 watchlist 既有題材
    "custom XPU": "XPU", "custom accelerator": "客製化晶片", "custom compute": "客製化晶片",
    "optical interconnect": "光通訊", "electro-optics": "光通訊",
    "DSP": "DSP", "SerDes": "SerDes", "Ethernet switch": "交換器晶片", "switch ASIC": "交換器晶片",
    "Tomahawk": "Tomahawk",
}


SELLSIDE_WEIGHT = 0.5      # src7 權重 = 其他來源(各算 1)的一半
SELLSIDE_MAX_AGE_DAYS = 3


def sellside_bonus_map(s, now):
    """sellside_insights.json → {題材: 熱度列};只收 surge,且檔案在 3 天內產生"""
    try:
        gen = dt.datetime.fromisoformat(str(s.get("generated_at")))
    except (TypeError, ValueError):
        return {}
    if gen.tzinfo is not None:      # 換成與 now 相同的本機時間(runner 為 UTC)再比較
        gen = gen.astimezone().replace(tzinfo=None)
    if (now - gen).days > SELLSIDE_MAX_AGE_DAYS:
        return {}
    return {h["theme"]: h for h in s.get("theme_heat") or [] if h.get("surge")}


def sellside_summary(s, s7):
    if not s:
        return None
    return {"label": s.get("label") or "投行公開觀點(非完整研究報告)", "version": s.get("version"),
            "generated_at": s.get("generated_at"), "sources": s.get("sources") or {},
            "surge": [{"theme": t, "banks": h.get("banks", []), "mentions_14d": h.get("mentions_14d"),
                       "examples": (h.get("examples") or [])[:3]} for t, h in s7.items()],
            "heat": [{k: h.get(k) for k in ("theme", "mentions_14d", "banks_14d", "banks", "surge")}
                     for h in (s.get("theme_heat") or [])[:8]],
            "note": "確認訊號:只替 A 區已被 src1–6 觸發的題材加分(權重 0.5),不能單獨觸發"}


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


# 2026-12-28:券商覆蓋保險 —— GAS 從報告檔名取代號,曾把「1210國票早報-…」的日期 1210 當成大成、
#   把「Semicon Taiwan 2026-20260907」的 0907 當成代號。digest 這端再用代號表擋一次。
COMPANY_TABLE = os.path.join("af_data", "company.csv.gz")    # 上市櫃代號(company.csv.gz 沒有名稱欄)
NAME_TABLE = os.path.join("ohlc_full", "names.json")         # 代號 → 簡稱(抓日 K 時記下)
_ID_PREFIX = re.compile(r"^(?:[0-9A-Fa-f]{16,}|\d{12,})_")


def load_code_names(base="."):
    """→ ({代號: 簡稱或 None}, 錯誤訊息)。代號以 company.csv.gz 為準,名稱用 ohlc_full/names.json"""
    import csv
    import gzip
    import io
    codes = {}
    try:
        with gzip.open(os.path.join(base, COMPANY_TABLE), "rb") as fh:
            for r in csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8")):
                if r.get("code"):
                    codes[r["code"].strip()] = None
    except (OSError, ValueError) as e:
        return {}, f"代號表讀取失敗:{str(e)[:80]}"
    try:
        names = json.load(open(os.path.join(base, NAME_TABLE), encoding="utf-8")) or {}
    except (OSError, ValueError):
        names = {}
    for c in codes:
        codes[c] = names.get(c)
    return codes, None


def _title_supports(title, code, name):
    """這個檔名是否真的在講這檔:代號出現在檔名開頭以外的位置、名稱出現在檔名裡,或開頭的代號後面緊接名稱"""
    t = _ID_PREFIX.sub("", os.path.basename(str(title or "")))
    if name and name in t:
        return True
    for m in re.finditer(r"(?<!\d)" + re.escape(code) + r"(?!\d)", t):
        if m.start() > 0:
            return True
    return False


def validate_broker_coverage(coverage, code_names):
    """→ (保留, 排除)。代號不在表上,或所有 sampleTitles 都只在檔名開頭出現代號且後面沒接對應名稱 → 排除"""
    keep, rejected = [], []
    if not code_names:
        return list(coverage or []), []
    for c in coverage or []:
        code = str(c.get("code") or "")
        titles = c.get("sampleTitles") or c.get("sample_titles") or []
        reason = None
        if code not in code_names:
            reason = "代號不在上市櫃代號表"
        elif titles and not any(_title_supports(t, code, code_names.get(code)) for t in titles):
            reason = "樣本檔名只在開頭出現代號、後面沒接對應名稱"
        if reason:
            rejected.append({"code": code, "reason": reason, "name": code_names.get(code),
                             "broker_count": c.get("recentBrokerCount", c.get("recent_broker_count")),
                             "sampleTitles": titles[:3]})
        else:
            keep.append(c)
    return keep, rejected


def source_health_summary(h):
    """頁面用:source_health.json 的摘要(source_health.py 在 digest 之後執行,把這份寫回 daily_digest.json)"""
    h = h or {}
    sm = h.get("summary") or {}
    return {"version": h.get("version"), "generated_at": h.get("generated_at"),
            "warn": sm.get("warn", 0), "stale": sm.get("stale", 0), "bad": sm.get("bad") or []}


def build_digest(today=None):
    """today:大會日曆用的日期(datetime.date);None = 台北時間今天。只影響日曆,不影響其他區塊。"""
    now = dt.datetime.now()

    # ── 讀各源 ──
    event = load_json("event_theme_raw.json") or {}
    newtheme = load_json("new_theme_candidates.json") or {}
    broker = load_json("broker_coverage.json") or {}
    _code_names, _cn_err = load_code_names()
    _bc_keep, broker_rejected = validate_broker_coverage(broker.get("coverage", []), _code_names)
    broker = dict(broker, coverage=_bc_keep)
    earnings = load_json("earnings_keywords.json") or {}  # src6
    investor = load_json("investor_day_signals.json") or {}  # 2026-10-12:investor day/技術大會
    tracker = load_json("theme_tracker.json") or {}  # 題材追蹤(AI語意+jieba整合,含首見/追蹤中)
    wl_sugg = load_json("watchlist_suggestions.json") or {}  # 2026-10-15:watchlist_suggester.py,缺檔不報錯
    term_heat = load_json("gnews_term_heat.json") or {}  # 2026-10-16:gnews_term_heat.py(D2 區),缺檔不報錯
    sellside = load_json("sellside_insights.json") or {}  # 2026-11-28 src7:投行公開觀點(sellside_insights.py),缺檔不報錯

    # 以個股為中心聚合:code -> {sources:set, detail:{}}
    stock_signals = defaultdict(lambda: {"sources": set(), "detail": {}})

    # src1-3:event_theme 的 stocks
    for s in event.get("stocks", []):
        code = s.get("code")
        if not code:
            continue
        sig = stock_signals[code]
        for src in s.get("sources", []):
            sig["sources"].add(src)  # cnyes/mops/wiki
        sig["detail"]["themes"] = s.get("themes", [])
        sig["detail"]["hit_count"] = s.get("hit_count", 0)
        if s.get("fermentation"):
            sig["sources"].add("wiki_preferment" if s["fermentation"] == "pre-ferment" else "wiki")
            sig["detail"]["fermentation"] = s["fermentation"]

    # src5:券商覆蓋率
    broker_surge = []
    for c in broker.get("coverage", []):
        code = c.get("code")
        if not code:
            continue
        if c.get("recentBrokerCount", c.get("recent_broker_count", 0)) >= 3:
            sig = stock_signals[code]
            sig["sources"].add("broker")
            sig["detail"]["broker_count"] = c.get("recentBrokerCount", c.get("recent_broker_count"))
            sig["detail"]["brokers"] = c.get("recentBrokers", c.get("recent_brokers", []))
            if c.get("surge"):
                broker_surge.append(code)

    # ── 分區 ──
    # A. 多源共振:兩種獨立的高信心型態,任一成立即納入
    #   (1) 跨來源類型共振(原邏輯):同一股被2種以上不同「來源類型」命中
    #       (cnyes關鍵字暴增/MOPS重訊/wiki關注度/券商覆蓋),來源類型多樣性代表
    #       訊號來自不同偵測機制,互相獨立佐證。
    #   (2) 2026-09-21新增:題材群聚共識(theme cluster):同一股被3個以上「不同
    #       關鍵字」命中,即使全部同屬「關鍵字暴增」這一種來源類型也算。
    #       根因:貿聯-KY(3665)在9/16曾同時被power shelf/sidecar power/
    #       power rack/HVDC/800V HVDC五個獨立關鍵字命中,股價於9/18真的噴出
    #       (+9.95%,逼近漲停)——但因為這五個關鍵字的t["source"]全部寫死是
    #       同一個字串「關鍵字暴增」,原本的source_count邏輯把它們全部收斂成
    #       同一個「來源類型」,n=1,永遠達不到>=2門檻,導致這組真實訊號完全
    #       沒進A區。多個獨立關鍵字同時收斂到同一檔股票,代表市場敘事正在
    #       往這檔股票集中,是跟MOPS+關鍵字同樣有效、甚至更強的共振型態。
    HIT_COUNT_THRESHOLD = 3
    resonance = []
    for code, sig in stock_signals.items():
        n = len(sig["sources"])
        hit_count = sig["detail"].get("hit_count", 0)
        via_source_diversity = n >= 2
        via_theme_cluster = hit_count >= HIT_COUNT_THRESHOLD
        if via_source_diversity or via_theme_cluster:
            resonance.append({
                "code": code,
                "source_count": n,
                "sources": sorted(sig["sources"]),
                "hit_count": hit_count,
                "themes": sig["detail"].get("themes", []),
                "fermentation": sig["detail"].get("fermentation"),
                "broker_count": sig["detail"].get("broker_count"),
                # 標記這筆是靠哪種型態達標,兩者皆達標時都標記(信心最高)
                "via_source_diversity": via_source_diversity,
                "via_theme_cluster": via_theme_cluster,
            })
    # 2026-11-28 src7 投行公開觀點:只能替「已經進 A 區」的股票加分(權重 = 其他來源的一半),
    #   不新增股票、不改 A 區門檻、不影響觀察名單天數。資料超過 3 天沒更新就不加分。
    s7 = sellside_bonus_map(sellside, now)
    for r in resonance:
        hit = sorted(set(r["themes"]) & set(s7))
        r["sellside"] = hit
        r["sellside_bonus"] = SELLSIDE_WEIGHT if hit else 0
    # 排序:兩種型態都達標的最優先,其次看來源數(src7 加 0.5),再看關鍵字命中數
    resonance.sort(key=lambda x: (-(x["via_source_diversity"] and x["via_theme_cluster"]),
                                   -(x["source_count"] + x["sellside_bonus"]), -x["hit_count"]))

    # B. 未發酵題材(src3)
    preferment_themes = []
    for t in event.get("themes", []):
        if t.get("wiki_stage") == "pre-ferment":
            preferment_themes.append({
                "theme": t["theme"],
                "ratio": t.get("ratio"),
                "baseline": t.get("baseline_mean"),
                "codes": t.get("codes", []),
                "names": t.get("names", {}),  # 2026-09-17新增
                "semantic_risk": t.get("semantic_risk", ""),
            })

    # C. 券商覆蓋暴增(src5)
    coverage_list = []
    for c in broker.get("coverage", []):
        cnt = c.get("recentBrokerCount", c.get("recent_broker_count", 0))
        if cnt >= 3:
            coverage_list.append({
                "code": c.get("code"),
                "broker_count": cnt,
                "brokers": c.get("recentBrokers", c.get("recent_brokers", [])),
                "surge": c.get("surge", False),
            })
    coverage_list.sort(key=lambda x: -x["broker_count"])

    # D. 熱度暴增題材(src1)
    surge_themes = []
    for t in event.get("themes", []):
        # src1 的 source 是「關鍵字暴增」(非 wiki/MOPS),暴增比達標即納入
        src = t.get("source", "")
        is_keyword_src = ("暴增" in src) or ("關鍵字" in src) or (src == "cnyes")
        if is_keyword_src and t.get("ratio", 0) >= 1.5:
            surge_themes.append({
                "theme": t["theme"], "ratio": t.get("ratio"),
                "codes": t.get("codes", []),
                "names": t.get("names", {}),  # 2026-09-17新增
            })
    surge_themes.sort(key=lambda x: -(x.get("ratio") or 0))

    # E. 新題材候選(優先讀theme_tracker整合結果:AI語意版🤖優先,jieba補充🔤降權)
    new_candidates = []
    if tracker.get("first_seen") or tracker.get("ongoing"):
        # 排序:both/ai優先(最可信) > jieba+高次數 > jieba其他;連續追蹤中排前面
        pool = []
        for e in tracker.get("ongoing", []):
            pool.append({**e, "_bucket": 0})  # 連續追蹤中最優先
        for e in tracker.get("first_seen", []):
            pool.append({**e, "_bucket": 1})
        pool.sort(key=lambda x: (x["_bucket"], _method_score(x.get("method")), -x.get("hits", 0)))
        for e in pool[:15]:
            new_candidates.append({
                "term": e.get("term"),
                "recent_hits": e.get("hits"),
                "is_brand_new": e.get("_bucket") == 1,
                "streak_days": e.get("streak_days", 1),
                "method": e.get("method", "jieba"),
                "reason": e.get("reason", ""),
                "stocks": e.get("stocks", []),
                "names": e.get("names", {}),  # 2026-09-18新增
            })
    else:
        # 降級:theme_tracker還沒產出時,退回讀jieba原始版(相容舊資料)
        for c in (newtheme.get("candidates", []))[:15]:
            new_candidates.append({
                "term": c.get("term"),
                "recent_hits": c.get("recent_hits"),
                "is_brand_new": c.get("is_brand_new"),
                "method": "jieba",
                "stocks": c.get("related_stocks", []),
            })

    # F. 國際法說訊號(src6)—— 頻率上升的關鍵詞,依公司整理
    earnings_rising = earnings.get("rising_keywords", [])
    intl_news_heat = earnings.get("intl_news_heat", [])  # 國際新聞每日熱度(CNBC+Yahoo)
    # 法說關鍵詞 → 台股題材對應見模組層 KW_TO_THEME
    # 統計每個「台股題材」被幾家國際大廠法說提及升溫
    theme_earnings_backing = defaultdict(lambda: {"companies": set(), "keywords": set()})
    for r in earnings_rising:
        theme = KW_TO_THEME.get(r["keyword"])
        if theme:
            theme_earnings_backing[theme]["companies"].add(r["symbol"])
            theme_earnings_backing[theme]["keywords"].add(r["keyword"])
    # 國際新聞熱度(CNBC+Yahoo)也算國際背書 —— 用 "新聞" 當來源標記
    for h in intl_news_heat:
        theme = KW_TO_THEME.get(h["keyword"])
        if theme:
            theme_earnings_backing[theme]["companies"].add("國際新聞")
            theme_earnings_backing[theme]["keywords"].add(h["keyword"])

    # F2. Investor day / 技術大會(investor_events.py):進行中活動的關鍵詞也算國際背書,
    # 公司標成「代號(活動名)」,跟法說來源區分;技術大會沒有單一公司時用大會名稱。
    investor_events = investor.get("events", [])
    for h in investor.get("keyword_hits", []):
        theme = KW_TO_THEME.get(h["keyword"])
        if theme:
            theme_earnings_backing[theme]["companies"].add(h.get("label") or f"{h['symbol']}({h['event']})")
            theme_earnings_backing[theme]["keywords"].add(h["keyword"])

    # G. 交叉:哪些題材「同時有台股訊號 + 國際法說背書」(最高價值)
    # 收集當日有台股訊號的題材(src1暴增 或 src3未發酵)
    tw_active_themes = set()
    for t in event.get("themes", []):
        src = t.get("source", "")
        is_keyword_src = ("暴增" in src) or ("關鍵字" in src) or (src == "cnyes")
        if t.get("wiki_stage") == "pre-ferment" or (is_keyword_src and t.get("ratio", 0) >= 1.5):
            tw_active_themes.add(t["theme"])
    cross_confirmed = []
    for theme, backing in theme_earnings_backing.items():
        n_intl = len(backing["companies"])
        in_tw = theme in tw_active_themes
        cross_confirmed.append({
            "theme": theme,
            "intl_companies": sorted(backing["companies"]),
            "intl_keywords": sorted(backing["keywords"]),
            "tw_active": in_tw,
            # 雙邊確認 = 台股有訊號 且 國際法說背書
            "dual_confirmed": in_tw and n_intl >= 1,
        })
    # 雙邊確認的排前面,再按國際家數
    cross_confirmed.sort(key=lambda x: (not x["dual_confirmed"], -len(x["intl_companies"])))

    digest = {
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "date": now.strftime("%Y%m%d"),
        "summary_counts": {
            "resonance": len(resonance),
            "preferment_themes": len(preferment_themes),
            "broker_coverage": len(coverage_list),
            "surge_themes": len(surge_themes),
            "new_candidates": len(new_candidates),
            "earnings_rising": len(earnings_rising),
            "investor_events": len(investor_events),
            "cross_confirmed": len([c for c in cross_confirmed if c["dual_confirmed"]]),
            # 2026-10-15:I 區只算 strong + suggest(watch 是首見觀察,不計)
            "watchlist_suggestions": len([x for x in wl_sugg.get("suggestions", [])
                                          if x.get("tier") in ("strong", "suggest")]),
        },
        "intl_news_heat": intl_news_heat,
        "A_multi_source_resonance": resonance,
        # 2026-11-28 src7:投行公開觀點(非完整研究報告),確認訊號,只替 A 區既有題材加分
        "H_sellside": sellside_summary(sellside, s7),
        "B_preferment_themes": preferment_themes,
        "C_broker_coverage": coverage_list,
        "C_broker_coverage_rejected": broker_rejected,
        "D_surge_themes": surge_themes,
        "E_new_candidates": new_candidates,
        # 2026-09-15新增:固定關鍵字清單裡「有動能但未過暴增門檻」的詞(暴增比0.8~1.5),
        # 跟E_new_candidates(src4發現的全新詞)不同來源——這個是src1既有追蹤詞的早期訊號,
        # 用同一套防小基數雜訊機制(enough_base),不會混入eMMC那種統計假訊號。
        "E2_near_miss": event.get("near_miss_themes", []),
        "F_earnings_rising": earnings_rising,
        # 2026-10-12:F2 = 國際大廠 investor day / 技術大會(進行中)+ 即將舉行的行事曆
        "F2_investor_events": investor_events,
        "F2_upcoming": investor.get("upcoming", [])[:10],
        "G_cross_confirmed": cross_confirmed,
        # 2026-10-15:I = 建議加入 themes_watchlist.txt 的詞(人工升格,不會自動加入)
        "I_watchlist_suggestions": wl_sugg.get("suggestions", []),
        "I_paste_block": wl_sugg.get("paste_block", ""),
        # 共識自動加入(AI片語拆詞=jieba詞,近7日>=2天+鉅亨基數夠):今日已寫入 watchlist 的詞、
        # 尚未達標的共識候選、加入滿30天未在偵測源1出現的(建議移除,不自動刪)
        "I_auto_added": wl_sugg.get("auto_added", []),
        "I_consensus": wl_sugg.get("consensus", []),
        "I_stale_auto_added": wl_sugg.get("stale_auto_added", []),
        "I_ai_failed": wl_sugg.get("ai_failed", False),
    }

    # ── 價量階段標籤(2026-10-06新增,price_stage.py)──
    # 讓每檔股票帶「潛伏/啟動/過熱」(stage)與價格位置(price_pos/range_pos)。
    # 2026-10-11:兩者已拆成獨立欄位——stage 只看近期漲幅與量能;price_pos 是
    # 近約40個交易日收盤價區間的位置(low/mid/high,daily_report 顯示🟢底部/
    # 🟡中段/🔴高檔),資料不足20日時為 None,下游要容忍。
    try:
        from price_stage import stage_for_codes
        codes = set()
        for r in resonance:
            codes.add(r["code"])
        for key in ("D_surge_themes", "B_preferment_themes"):
            for t in digest.get(key, []):
                codes.update(t.get("codes", []))
        for c in new_candidates:
            codes.update(c.get("stocks", []))
        stage_map = stage_for_codes(codes, event.get("overheat", {}))
        digest["price_stage"] = stage_map
        for r in resonance:
            info = stage_map.get(r["code"])
            if info:
                r["stage"] = info.get("stage")
                r["price_pos"] = info.get("price_pos")    # 可能是 None(區間不足20日或價格持平)
                r["range_pos"] = info.get("range_pos")
                r["chg20"] = info.get("chg20")
                r["chg5"] = info.get("chg5")
    except Exception as e:
        print(f"  ⚠ 價量階段標籤略過: {e}")
        digest["price_stage"] = {}

    # ── D2. 產業術語熱度(2026-10-16新增,gnews_term_heat.py)──
    # 鉅亨基數不足、偵測源1永遠不會觸發的 watchlist 詞,改查 Google News 的暴增/新出現/關注。
    # 只是參考區塊:不進 A 區、不改任何門檻;沒有資料時不寫欄位(輸出與改動前相同)。
    d2 = [t for t in term_heat.get("terms", []) if t.get("status") in ("surge", "new", "watch")]
    if d2:
        digest["D2_term_heat"] = d2
        digest["D2_term_heat_meta"] = {k: term_heat.get(k) for k in ("generated_at", "n_terms", "counts")}

    # ── 大會日曆(2026-10-16新增,events_calendar.py,v1 僅顯示)──
    # 大會前後兩週題材新聞密度會自然升高(可預期的事件效應)。只加背景與 A 區標記,
    # 不改變任何門檻、A 區的納入與排序;沒有事件時不寫 events 欄位(輸出與改動前相同)。
    # 任何錯誤整段略過,不影響其他區塊。
    try:
        from events_calendar import window, tag_for_theme
        cal_today = today or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
        events = window(cal_today)
        if events:
            digest["events"] = events
            for r in resonance:
                t = tag_for_theme(r.get("themes", []), cal_today, events=events)
                if t:
                    r["event_tag"] = t
    except Exception as e:
        print(f"  ⚠ 大會日曆略過: {e}")
    # 2026-11-30 v2026-11-30-bbsig:庫藏股訊號(近 5 日的董事會決議買回 / 執行完畢;只描述)
    bb = load_json("buyback_signals.json")
    if bb:
        digest["K_buyback"] = buyback_summary(bb, digest, now)
        ev = load_json("buyback_eval.json")      # 2026-11-30 bbeval:預先登記的事後表現追蹤(只帶主結果)
        if ev:
            digest["K_buyback"]["eval"] = {k: ev.get(k) for k in ("version", "prereg", "n_events", "pending", "tracking_since")}
            digest["K_buyback"]["eval"]["main"] = ev.get("main")
    # 2026-12-02 v2026-12-02-cyber:資安題材分組關鍵詞(cyber_theme.py;只描述,權重未經驗證)
    cy = load_json("cyber_theme.json")
    if cy:
        digest["cyber"] = cyber_summary(cy)
    # 2026-11-30 v2026-11-30-csbt:共識策略回測的歷史統計(只描述;樣本不足時頁面不顯示數字)
    bt = load_json("backtest_out/consensus_bt.json")
    if bt:
        digest["J_consensus_bt"] = consensus_bt_summary(bt)
    return digest


def buyback_summary(bb, digest, now, days=5):
    """近 days 日的庫藏股公告;同時出現在 A 區多源共振或錯殺回檔名單的,加註交叉標記"""
    cut = (now.date() - dt.timedelta(days=days)).isoformat()
    a_codes = {str(r.get("code")) for r in digest.get("A_multi_source_resonance") or []}
    dis = set()
    try:
        dis = {str(x.get("stock_id")) for x in ((load_json("daily.json") or {}).get("disloc") or {}).get("items") or []}
    except Exception:      # noqa: BLE001
        pass
    ev = []
    for e in bb.get("events") or []:
        if (e.get("date") or "") < cut or e.get("type") not in ("resolution", "completed"):
            continue
        x = dict(e)
        x["cross"] = [t for t, s in (("多源共振", a_codes), ("錯殺回檔", dis)) if e.get("code") in s]
        ev.append(x)
    return {"version": bb.get("version"), "generated_at": bb.get("generated_at"), "tracking_since": bb.get("tracking_since"),
            "market": bb.get("market"), "sources": bb.get("sources"), "notes": bb.get("notes", []), "days": days, "events": ev}


def cyber_summary(cy):
    """頁面用:有分數的組(依事件 / 中期 / 結構分開)、受惠股前 10、受害者、觀察名單、資料限制"""
    keep = ("id", "name", "kind", "window", "in_total", "score", "ratio", "z", "today_raw", "today_src4", "top_terms",
            "multipliers", "no_stock_map")
    return {"version": cy.get("version"), "date": cy.get("date"), "generated_at": cy.get("generated_at"),
            "total": cy.get("total"), "surge_ratio": cy.get("surge_ratio"), "z": cy.get("z"),
            "baseline_days": cy.get("baseline_days"), "rotation_flag": cy.get("rotation_flag"),
            "ai_group_return_pct": cy.get("ai_group_return_pct"),
            "groups": [{k: g.get(k) for k in keep} for g in cy.get("groups") or [] if (g.get("score") or 0) > 0.05 or g.get("today_src4")],
            "beneficiaries": (cy.get("beneficiaries") or [])[:10], "victims": cy.get("victims") or [],
            "watch_warnings": cy.get("watch_warnings") or [], "data_limitation": cy.get("data_limitation") or [],
            "lead_candidates": cy.get("lead_candidates") or [], "divergence": cy.get("divergence"),
            "n_purity_stale": len(cy.get("purity_stale") or []),
            # v2026-12-06:量子催化、法規倒數、PQC 傳導、風險旗標、未上市實體、觀察區
            "observe": (cy.get("observe") or [])[:6], "quantum_catalyst": cy.get("quantum_catalyst") or [],
            "next_node": cy.get("next_node"), "pqc_progress": cy.get("pqc_progress") or [],
            "risk_flags": cy.get("risk_flags") or [], "unlisted_entities": cy.get("unlisted_entities") or [],
            "n_accelerator_stale": len(cy.get("accelerator_stale") or []),
            # v2026-12-22:規格受惠區(benefit_level=spec)、晶片／設備漏洞事件、風險提醒
            "spec_beneficiaries": (cy.get("spec_beneficiaries") or [])[:8], "chip_vuln": cy.get("chip_vuln") or [],
            "risk_notes": cy.get("risk_notes") or [],
            "notes": cy.get("notes") or []}


def consensus_bt_summary(bt):
    """頁面用的精簡版:每個策略 × 參數 × 分組一列(含樣本不足),主結果 = 實際成本、後段樣本、相對 B0d 的超額(r1)。"""
    rows = []
    for r in bt.get("results", []):
        m = (r.get("cost") or {}).get("oos") or {}
        rows.append({"strategy": r.get("strategy"), "label": r.get("label"), "params": r.get("params"),
                     "group": r.get("group"), "status": r.get("status"), "status_bonf": r.get("status_bonf"),
                     "n": m.get("n"), "dates": m.get("dates"), "win": m.get("win"), "E_pct": m.get("E_pct"),
                     "ci_pct": m.get("ci_pct"), "vs_b0d_pct": m.get("vs_b0d_pct"), "vs_b0d_ci": m.get("vs_b0d_ci"),
                     "vs_b0d_dates": m.get("vs_b0d_dates"),
                     "n_all": ((r.get("cost") or {}).get("all") or {}).get("n")})
    return {"version": bt.get("version"), "generated_at": bt.get("generated_at"), "period": bt.get("period"),
            "grid_size": bt.get("grid_size"), "n_tests": bt.get("n_tests"), "alpha_bonf": bt.get("alpha_bonf"),
            "tpex_ok": bt.get("tpex_ok"), "twse_ok": bt.get("twse_ok"), "coverage": bt.get("coverage"), "fixes": bt.get("fixes", []),
            "notes": bt.get("notes", []), "rows": rows}


def save_consensus_history(d, base="."):
    """每日存 A 區(含來源)與 G 區,讓之後的回測有國際端與來源組成的歷史(v2026-11-30-csbt)。"""
    day = d.get("date")
    if not day:
        return None
    out = {"date": day,
           "A": [{"code": r.get("code"), "sources": r.get("sources") or [], "themes": r.get("themes") or [],
                  "price_pos": r.get("price_pos")} for r in d.get("A_multi_source_resonance") or []],
           "G": [{"theme": g.get("theme"), "dual_confirmed": bool(g.get("dual_confirmed")), "tw_active": bool(g.get("tw_active")),
                  "intl_companies": g.get("intl_companies") or []} for g in d.get("G_cross_confirmed") or []]}
    os.makedirs(os.path.join(base, "consensus_history"), exist_ok=True)
    p = os.path.join(base, "consensus_history", day + ".json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return p


def _stage_tag(d, code):
    """顯示用:' [🔴過熱+35%⚠注意交易]';沒資料回空字串。"""
    info = (d.get("price_stage") or {}).get(code)
    if not info:
        return ""
    try:
        from price_stage import tag
        return f" [{tag(info)}]"
    except Exception:
        return ""


def print_digest(d):
    print("=" * 60)
    print(f"每日題材雷達摘要  {d['date']}")
    print("=" * 60)
    c = d["summary_counts"]
    print(f"多源共振{c['resonance']} | 未發酵題材{c['preferment_themes']} | "
          f"券商覆蓋{c['broker_coverage']} | 暴增題材{c['surge_themes']} | "
          f"新候選{c['new_candidates']} | 雙邊確認{c.get('cross_confirmed',0)}")

    # 大會日曆(2026-10-16新增):前後兩週內的大會;沒有事件時不印這一節
    if d.get("events"):
        try:
            from events_calendar import format_line
            print("\n📅 大會日曆(前後兩週;大會前後題材熱度上升可能是事件效應,非投資訊號)")
            for e in d["events"]:
                print(format_line(e))
        except Exception as e:
            print(f"  ⚠ 大會日曆顯示略過: {e}")

    # G. 最高價值:台股訊號 × 國際法說雙邊確認
    print("\n▍G. 雙邊確認題材(台股訊號 × 國際法說背書 — 最高價值)")
    dual = [x for x in d.get("G_cross_confirmed", []) if x["dual_confirmed"]]
    if dual:
        for x in dual:
            print(f"  ✅ {x['theme']}  台股訊號✓ + 國際法說: {' '.join(x['intl_companies'])} "
                  f"({' '.join(x['intl_keywords'][:4])})")
    else:
        print("  (今日無雙邊確認)")
    # 只有國際法說、台股還沒燒的(發酵前純訊號)
    intl_only = [x for x in d.get("G_cross_confirmed", []) if not x["tw_active"] and len(x["intl_companies"]) >= 2]
    if intl_only:
        print("\n  ○ 國際先行、台股未燃(最前緣 — 國際法說已提,台股新聞未跟上):")
        for x in intl_only[:6]:
            print(f"    {x['theme']}  國際: {' '.join(x['intl_companies'])} ({' '.join(x['intl_keywords'][:3])})")

    print("\n▍A. 多源共振個股(被多個獨立訊號同時命中)")
    h7 = d.get("H_sellside") or {}
    for x in h7.get("surge") or []:
        print("  投行公開觀點:%s(%s,14 天內 %s 篇)" % (x["theme"], "、".join(x["banks"]), x["mentions_14d"]))
    if d["A_multi_source_resonance"]:
        for r in d["A_multi_source_resonance"]:
            ferm = " 🌱未發酵" if r.get("fermentation") == "pre-ferment" else ""
            themes = "/".join(r["themes"][:3]) if r["themes"] else ""
            tags = []
            if r.get("via_source_diversity"):
                tags.append(f"{r['source_count']}源: {' '.join(r['sources'])}")
            if r.get("via_theme_cluster"):
                tags.append(f"🌾題材群聚: {r['hit_count']}個關鍵字同時命中")
            _stg = _stage_tag(d, r["code"])
            _evt = f"  {r['event_tag']}" if r.get("event_tag") else ""   # 大會標記,只顯示,不影響排序
            print(f"  {r['code']}  [{' | '.join(tags)}]{ferm}{_stg}  {themes}{_evt}")
    else:
        print("  (今日無多源共振)")

    print("\n▍B. 未發酵題材(發酵前緣 — 大眾認知剛翹頭)")
    for t in d["B_preferment_themes"]:
        risk = " ⚠" + t["semantic_risk"][:20] if t.get("semantic_risk") else ""
        names = t.get("names", {})  # 2026-09-17新增,舊來源查無此欄位時優雅退回純代碼
        stock_str = " ".join(f"{cd}{names.get(cd,'')}" for cd in t["codes"][:5])
        print(f"  {t['theme']}  暴增{t['ratio']} 基線{t['baseline']}  股:{stock_str}{risk}")

    print("\n▍C. 券商覆蓋暴增(機構領先 — 多家券商同時cover)")
    for c in d["C_broker_coverage"]:
        flag = " 🔥" if c["surge"] else ""
        print(f"  {c['code']}  {c['broker_count']}家券商{flag}  {' '.join(c['brokers'])}")

    print("\n▍D. 熱度暴增題材(新聞討論升溫)")
    for t in d["D_surge_themes"][:8]:
        names = t.get("names", {})  # 2026-09-17新增
        stock_str = " ".join(f"{cd}{names.get(cd,'')}{_stage_tag(d, cd)}" for cd in t["codes"][:5])
        print(f"  {t['theme']}  暴增{t['ratio']}  股:{stock_str}")

    if d.get("D2_term_heat"):
        meta = d.get("D2_term_heat_meta") or {}
        print(f"\n▍D2. 產業術語熱度(Google News — 鉅亨基數不足的 {meta.get('n_terms', '?')} 個 watchlist 詞,參考用)")
        mark = {"surge": "🔥暴增", "new": "🆕新出現", "watch": "👀關注"}
        for t in d["D2_term_heat"][:10]:
            stk = " ".join(t.get("codes", [])[:5])
            ratio = f" 暴增{t['ratio']}" if t["status"] != "new" else ""
            print(f"  {mark.get(t['status'], t['status'])} {t['term']}  近{t['recent']}則 前段{t['earlier']}則{ratio}"
                  + (f"  股:{stk}" if stk else ""))
            if t.get("ai_companies"):   # 2026-10-16:term_stock_ai(AI 讀標題 + 程式驗證引用)
                ai = " ".join(f"{c['code']}{c['name']}({c['role']})" for c in t["ai_companies"][:5])
                print(f"      AI標題引用:{ai}")

    print("\n▍E. 新題材候選(參考 — 需人工判斷)")
    for c in d["E_new_candidates"][:8]:
        tag = "🆕" if c["is_brand_new"] else ""
        names = c.get("names", {})
        stocks = c.get("stocks", [])
        stk = "  股:" + " ".join(f"{cd}{names.get(cd,'')}" for cd in stocks) if stocks else ""
        print(f"  {tag}{c['term']}  近{c['recent_hits']}次{stk}")

    print("\n▍E2. 近期關注(固定追蹤詞,有動能但未達暴增門檻)")
    if d.get("E2_near_miss"):
        for t in d["E2_near_miss"][:10]:
            print(f"  👀{t['theme']}  暴增比{t['ratio']}  近{t['recent_count']}次")
    else:
        print("  (今日無)")

    print("\n▍F. 國際法說關鍵詞升溫(src6 — 季度更新,供應鏈端訊號)")
    er = d.get("F_earnings_rising", [])
    if er:
        for r in er[:12]:
            flag = "🆕新提及" if r.get("prev_count", 0) == 0 else f"↑{r.get('prev_count')}→{r.get('this_count')}"
            print(f"  {r['symbol']:5s} {r['keyword']:18s} [{r['category']}] {flag}")
    else:
        print("  (無 src6 資料,或非財報季)")

    print("\n▍F2. 國際大廠 Investor Day / 技術大會(活動日起5天內)")
    ev = d.get("F2_investor_events", [])
    if ev:
        for e in ev[:10]:
            top = " ".join(f"{k}×{v['count']}" for k, v in list(e.get("keywords", {}).items())[:6])
            when = f"{e['event_date']}(D+{e['day_offset']})" if e.get("event_date") else "近期"
            head = e['name'] if e.get('type') == 'conference' else f"{e['symbol']} {e['name']} {e['event']}"
            print(f"  {head} {when} "
                  f"報導{e.get('news_count', 0)} recap{e.get('recap_count', 0)}  {top}")
    else:
        print("  (目前沒有進行中的活動)")
    up = d.get("F2_upcoming", [])
    if up:
        print("  即將舉行:" + "、".join(f"{u['date']} {u['symbol']} {u['event']}" for u in up[:6]))

    print("\n▍I. Watchlist 自動加入與建議")
    added = d.get("I_auto_added", [])
    if added:
        print("  ✅ 今日自動加入 themes_watchlist.txt(題材源共識):")
        for a in added:
            names = a.get("names", {})
            stk = " ".join(f"{cd}{names.get(cd, '')}" for cd in a.get("stocks", [])[:5])
            print(f"    {a['term']}  共識{a['consensus_days']}天 ← {'、'.join(a['ai_phrases'][:3])}  "
                  f"cnyes暴增{a.get('cnyes_ratio')}" + (f"  股:{stk}" if stk else ""))
    if d.get("I_ai_failed"):
        print("  ⚠ AI 語意萃取今天失敗,共識自動加入暫停一天")
    pend = [c for c in d.get("I_consensus", []) if c.get("status") != "auto_added"]
    if pend:
        print("  ⏳ 共識候選(未加入):" + "、".join(f"{c['term']}({c['status']})" for c in pend[:8]))
    for x in d.get("I_stale_auto_added", []):
        print(f"  🗑 建議移除 {x['term']}(自動加入於 {x['promoted_date']},30天未在暴增/近期關注出現)")
    print("  ── 以下為分級建議,不會自動寫入 ──")
    sugg = d.get("I_watchlist_suggestions", [])
    if sugg:
        mark = {"strong": "⭐strong", "suggest": "➕suggest", "watch": "👀watch"}
        for x in sugg:
            src = "🔤" if _method_score(x.get("method"))[0] == 3 else "🤖"
            if x.get("cnyes_ratio") is None:
                cn = "cnyes未查"
            elif x.get("cnyes_truncated"):
                cn = "cnyes新聞量過大,數字不可信"
            elif x.get("cnyes_viable") is None:
                cn = "cnyes可用性未知(查詢全0則)"
            else:
                cn = f"cnyes暴增{x.get('cnyes_ratio')} {'✓可用' if x['cnyes_viable'] else '✗基數不足'}"
            names = x.get("names", {})
            stk = " ".join(f"{cd}{names.get(cd, '')}" for cd in x.get("stocks", [])[:5])
            print(f"  {mark.get(x.get('tier'), x.get('tier'))} {src}{x['term']}  連{x.get('streak_days')}天  "
                  f"{cn}" + (f"  股:{stk}" if stk else ""))
        print("  ── 可直接貼進 themes_watchlist.txt(strong/suggest 且 cnyes 可用)──")
        print("\n".join("  " + t for t in (d.get("I_paste_block") or "").splitlines()) or "  (無)")
    else:
        print("  (今日無建議,或 watchlist_suggestions.json 不存在)")


def main():
    import sys
    today = None
    if "--today" in sys.argv:      # 測試用:指定大會日曆的日期(YYYY-MM-DD)
        today = dt.date.fromisoformat(sys.argv[sys.argv.index("--today") + 1])
    d = build_digest(today)
    print_digest(d)
    with open("daily_digest.json", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    print(f"\n→ daily_digest.json 已寫出")
    try:
        print(f"→ {save_consensus_history(d)}")
    except Exception as e:      # noqa: BLE001
        print(f"  ⚠ 共識歷史略過: {e}")


if __name__ == "__main__":
    main()
