# -*- coding: utf-8 -*-
"""動態題材池與上下頁門檻(v2026-12-03-dyn)"""
import datetime as dt
import json
import os

import theme_auto as A
import theme_dynamic as D


def w(base, p, o):
    with open(os.path.join(base, p), "w", encoding="utf-8") as f:
        json.dump(o, f, ensure_ascii=False)


class FakeLLM:
    available = ["fake"]

    def __init__(self, out):
        self.out = out

    def ask_json(self, system, user):
        return self.out, "fake"


def _digest(base, day="20261202"):
    w(base, "daily_digest.json", {"date": day,
       "D_surge_themes": [{"theme": "玻璃基板", "codes": ["3481", "6789", "1802"], "ratio": 2.0},
                          {"theme": "巴菲特", "codes": [], "ratio": 3}],
       "D2_term_heat": [{"term": "TGV", "status": "surge", "codes": ["3481", "6789"]}],
       "E_new_candidates": [{"term": "TGV 鑽孔", "stocks": ["6789", "3374"], "sources": ["technews", "ctee"]}]})
    w(base, "theme_tracker.json", {"ongoing": [{"term": "玻璃基板", "sources": ["cnyes", "ctee", "technews"], "stocks": ["3481", "1802"],
                                                "streak_days": 3, "method": "jieba"}], "first_seen": []})


def test_collect_terms_families_and_stopwords(tmp_path):
    base = str(tmp_path)
    _digest(base)
    t = D.collect_terms(base, dt.date(2026, 12, 2))
    assert "巴菲特" not in t
    assert t["玻璃基板"]["families"] == {"radar", "discovery"}
    assert t["TGV"]["families"] == {"radar"}


def test_cluster_llm_only_uses_given_terms():
    terms = {"玻璃基板": {"codes": ["3481"], "families": {"radar"}}, "TGV": {"codes": [], "families": {"radar"}}}
    out = D.cluster_llm(terms, FakeLLM({"themes": [{"name": "玻璃基板", "terms": ["玻璃基板", "TGV", "亂編的詞"], "codes": ["3481", "12"]}]}))
    assert out == [{"name": "玻璃基板", "terms": ["玻璃基板", "TGV"], "existing": None, "llm_codes": ["3481"]}]


def test_cluster_fallback_by_stock_overlap():
    terms = {"A詞": {"codes": ["1", "2", "3"], "sources": {"x", "y"}, "families": set()},
             "B詞": {"codes": ["1", "2", "3", "4"], "sources": {"x"}, "families": set()},
             "C詞": {"codes": ["8", "9"], "sources": {"x"}, "families": set()}}
    cl = D.cluster_fallback(terms)
    names = sorted(tuple(sorted(c["terms"])) for c in cl)
    assert ("A詞", "B詞") in names and ("C詞",) in names


def test_run_creates_merges_blocks(tmp_path):
    base = str(tmp_path)
    _digest(base)
    w(base, "coverage_business.json", {"stocks": {"3374": {"biz": "精材 TGV 玻璃穿孔"}}})
    llm = FakeLLM({"themes": [{"name": "玻璃基板", "terms": ["玻璃基板", "TGV", "TGV 鑽孔"], "codes": ["3374", "2330"]}]})
    doc = D.run(base, dt.date(2026, 12, 2), llm=llm, coverage_lookup=lambda q: ["3481", "1802"] if q == "玻璃基板" else [],
                static_match=lambda t: [])
    (tid, th), = doc["themes"].items()
    assert th["name"] == "玻璃基板" and th["dynamic"]["method"] == "llm"
    assert th["extra"][:2] == ["3481", "1802"] and "3374" in th["extra"] and "2330" not in th["extra"]   # AI 建議要有業務描述佐證
    assert "6789" in th["extra"]                                     # 2 個來源點名(cnyes + google_news / technews)
    # 第二天:同一詞 → 併入同一題材,不新建
    doc = D.run(base, dt.date(2026, 12, 3), llm=FakeLLM({"themes": [{"name": "玻璃基板封裝", "terms": ["TGV"], "codes": []}]}),
                coverage_lookup=lambda q: [], static_match=lambda t: [])
    assert list(doc["themes"]) == [tid]
    # 使用者封鎖
    w(base, "theme_dynamic_overrides.json", {"block": [tid]})
    doc = D.run(base, dt.date(2026, 12, 4), llm=llm, coverage_lookup=lambda q: ["3481", "1802"], static_match=lambda t: [])
    assert tid not in doc["themes"]


def _cand(cid, groups, n=6, dyn=False):
    return {"id": cid, "dynamic": {"created": "x"} if dyn else None,
            "auto": {"heat": len(groups), "heat_groups": groups, "max_ratio": 1.0, "n_stocks": n, "signals": {}}}


def test_lifecycle_promote_retain_drop(tmp_path):
    base = str(tmp_path)
    st = {"_lifecycle": {"active": {}, "log": [], "bootstrapped": "2026-11-30"}}
    days = ["2026-12-01", "2026-12-02", "2026-12-03"]
    sel = []
    for i, d in enumerate(days):
        cands = [_cand("hot", ["雷達", "主動發現"]), _cand("one", ["雷達"]), _cand("thin", ["雷達", "美股"], n=3),
                 _cand("hot2", ["雷達", "美股"]), _cand("hot3", ["雷達", "美股"], dyn=True)]
        sel = A.lifecycle_select(cands, st, d, slots=5, base=base)
        if i == 0:
            assert sel == []                                         # 第一天:只 1 天有 ≥ 2 類 → 還不夠
        if i == 1:
            assert sorted(c["id"] for c in sel) == ["hot", "hot2"]   # 第二天:3 個合格,每天最多新增 2 個
    ids = [c["id"] for c in sel]
    assert sorted(ids) == ["hot", "hot2", "hot3"]                    # 第三天補上 hot3(動態題材)
    assert "one" not in ids and "thin" not in ids                  # 只有 1 類 / 個股不足 4 檔 → 不上
    promoted = [x["id"] for x in st["_lifecycle"]["log"] if x["action"] == "promote"]
    assert set(promoted) <= {"hot", "hot2", "hot3"} and len(promoted) >= 2
    # 連續 10 天沒有任何訊號 → 下架
    d0 = dt.date(2026, 12, 4)
    for k in range(10):
        A.lifecycle_select([_cand(c, []) for c in ("hot", "hot2", "hot3", "one", "thin")], st, (d0 + dt.timedelta(days=k)).isoformat(),
                           slots=5, base=base)
    assert st["_lifecycle"]["active"] == {}
    assert any(x["action"] == "drop" and "沒有任何訊號" in x["why"] for x in st["_lifecycle"]["log"])


def test_lifecycle_capacity(tmp_path):
    st = {"_lifecycle": {"active": {"a": {"since": "x"}, "b": {"since": "x"}, "c": {"since": "x"}}, "log": [], "bootstrapped": "x"}}
    sel = A.lifecycle_select([_cand("a", ["雷達"]), _cand("b", ["雷達", "美股"]), _cand("c", ["雷達", "美股", "台股籌碼"])],
                             st, "2026-12-03", slots=2, base=str(tmp_path))
    assert [c["id"] for c in sel] == ["c", "b"]                     # 名額不足 → 熱度低的先下


def test_existing_theme_gets_terms(tmp_path):
    base = str(tmp_path)
    _digest(base)
    llm = FakeLLM({"themes": [{"name": "AI 伺服器", "terms": ["TGV"], "codes": [], "existing": "ai_server"},
                              {"name": "亂", "terms": ["玻璃基板"], "codes": [], "existing": "不存在的id"}]})
    doc = D.run(base, dt.date(2026, 12, 2), llm=llm, coverage_lookup=lambda q: [], static_match=lambda t: [],
                existing={"ai_server": "AI 伺服器 / 網通"})
    assert doc["alias_ext"] == {"ai_server": {"TGV": "2026-12-02"}}
    w(base, "theme_auto_map.json", {"fixed": [], "max_themes": 5, "themes": {
        "ai_server": {"name": "AI 伺服器", "aliases": ["GB300"], "coverage": [], "baskets": [], "us_groups": []}}})
    hits, _, _, _ = A.radar_hits({"D2_term_heat": [{"term": "TGV", "status": "surge"}]},
                                 {"ai_server": {"name": "AI 伺服器", "aliases": ["GB300", "TGV"]}})
    assert hits["ai_server"]["surge"] == ["TGV"]


# ------------------------------------------------------------------ 第 2 / 3 階段
def test_intl_flow_hits(tmp_path):
    base = str(tmp_path)
    w(base, "group_flow.json", {"generated": "2026-12-02 05:00:00", "themes": [
        {"theme": "PCB/CCL/載板", "status": "partial", "direction": "up", "hot_up": ["tw", "jp"], "overseas_lead": False},
        {"theme": "記憶體", "status": "partial", "direction": "up", "hot_up": ["tw"], "overseas_lead": False},
        {"theme": "軟體/SaaS/資安", "status": "quiet", "direction": None, "hot_up": [], "overseas_lead": True},
        {"theme": "AI GPU", "status": "consensus", "direction": "up", "hot_up": ["us", "tw", "kr"], "overseas_lead": False}]})
    tmap = {"pcb": {"baskets": ["PCB/CCL/載板"]}, "memory": {"baskets": ["記憶體"]},
            "cyber": {"baskets": [], "flow_baskets": ["軟體/SaaS/資安"]}, "gpu": {"baskets": ["AI GPU"]}}
    h = A.intl_flow_hits(base, tmap, dt.date(2026, 12, 3))
    assert set(h) == {"pcb", "cyber", "gpu"}                       # 記憶體只有台股熱 → 不算
    assert "海外先動" in h["cyber"][0] and "跨市場共識流入" in h["gpu"][0]
    assert A.intl_flow_hits(base, tmap, dt.date(2026, 12, 9)) == {}   # 資料太舊不用


def test_sellside_hits(tmp_path):
    base = str(tmp_path)
    w(base, "sellside_insights.json", {"theme_heat": [{"theme": "低軌衛星", "surge": True, "banks": ["DB", "MS"]},
                                                      {"theme": "記憶體", "surge": False, "banks": ["DB"]}]})
    h = A.sellside_hits(base, {"leo_sat": {"name": "低軌衛星", "aliases": []}, "memory": {"name": "記憶體", "aliases": []}})
    assert h == {"leo_sat": ["低軌衛星(DB、MS)"]}


def test_social_signal_trends_and_baseline():
    d = {"name": "資安", "aliases": ["資安", "PQC", "零信任"]}
    names = {"6690": "安碁資訊", "7765": "中華資安"}
    social = {"gt": [{"q": "6690", "news": []}, {"q": "益生菌", "news": []}], "ptt": [], "hn": []}
    st = {}
    out = A.social_signal("cyber", d, ["6690", "7765"], social, st, "2026-12-03", names)
    assert out == ["Google 熱搜:6690"]
    # PTT / HN:基準不足 5 天不判定;夠了且 ≥ 2 倍 → 訊號
    for i in range(5):
        A.social_signal("cyber", d, [], {"gt": [], "ptt": ["閒聊"], "hn": []}, st, f"2026-11-2{i}", names)
    soc = {"gt": [], "ptt": ["[新聞] 資安股大漲", "[情報] 中華資安 法說", "[標的] 資安 零信任"], "hn": ["PQC migration starts", "PQCX tool"]}
    out = A.social_signal("cyber", d, ["7765"], soc, st, "2026-12-04", names)
    assert out and out[0].startswith("PTT / HN 標題 4 則")            # PQCX 不算(單字邊界)
    assert st["cyber"]["social"]["2026-12-04"] == 4


def test_social_heat_parsers():
    import social_heat as S

    class R:
        def __init__(self, text=None, j=None):
            self.text, self._j = text or "", j

        def json(self):
            return self._j
    pages = {"https://www.ptt.cc/bbs/Stock/index.html":
             '<div class="title"> <a href="/a">[新聞] 資安股</a></div><div class="title"><a href="/b">[公告] 板規</a></div>'
             '<a class="btn wide" href="/bbs/Stock/index9.html">&lsaquo; 上頁</a>',
             "https://www.ptt.cc/bbs/Stock/index9.html": '<div class="title"><a href="/c">[標的] PQC &amp; 量子</a></div>'}
    get = lambda u, p: R(pages.get(u, ""))      # noqa: E731
    assert S.ptt_titles(get, lambda s: None) == ["[新聞] 資安股", "[標的] PQC & 量子"]
    rss = "<item><title>6690</title><ht:news_item_title>安碁 資安</ht:news_item_title></item>"
    assert S.google_trends(lambda u, p: R(rss), lambda s: None) == [{"q": "6690", "news": ["安碁 資安"]}]
    hn = S.hn_titles(dt.datetime(2026, 12, 3, tzinfo=dt.timezone.utc), lambda u, p: R(j={"hits": [{"title": "PQC"}, {"x": 1}]}),
                     lambda s: None)
    assert hn == ["PQC"]
