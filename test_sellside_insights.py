# -*- coding: utf-8 -*-
"""src7 投行公開觀點:解析(實際頁面快照 fixtures/src7/)、題材比對、熱度與 surge、穩定性(失敗隔離、stale、不重複)"""
import datetime as dt
import json
import os
import shutil

import pytest

import sellside_insights as S

FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "src7")
read = lambda n: open(os.path.join(FX, n), encoding="utf-8").read()
D = dt.date


def test_parse_db_rss_fixture():
    out = S.parse_db_rss(read("db_rss.xml"))
    assert len(out) == 3
    assert out[0]["title"] == "Structured Thoughts: Fund Flows, K shapes and Datacenters"
    assert out[0]["date"] == "2026-11-25" and out[1]["date"] == "2026-11-24" and out[2]["date"] == "2026-11-17"
    assert out[0]["url"].startswith("https://www.dbresearch.com/") and len(out[1]["summary"]) <= 200
    assert "satellites" in out[1]["_text"]                    # 比對用全文,不只 200 字摘要


def test_parse_ms_fixture():
    out = S.parse_ms(read("ms_insights.html"))
    assert [x["title"] for x in out] == ["What’s Driving Healthcare Growth?", "Consumers Write a New Prescription for Healthcare",
                                         "Cryptocurrency Exchange Traded Products", "What Happens When AI Enters the Physical World?"]
    assert out[0]["url"] == "https://www.morganstanley.com/insights/articles/healthcare-leaders-discuss-reshaping-industry-global-healthcare-conference-2026"
    assert out[0]["category"] == "Investment Banking" and out[0]["date"] is None   # 列表沒有日期


def test_parse_hsbc_fixture():
    out = S.parse_hsbc(read("hsbc_insights.html"))
    assert [x["date"] for x in out] == ["2026-11-09", "2026-11-19", "2026-11-17"]
    assert out[0]["url"] == "https://www.business.hsbc.com/en-gb/insights/trade-pulse-survey-2026"
    assert out[0]["summary"].startswith("Explore the views") and out[2]["category"] == "Global Investment Research"


def test_parsers_detect_structure_change():
    assert S.parse_ms("<html><a href='/insights/x'>x</a></html>") == []     # 結構改版 → 0 筆(run 會標 fail)
    with pytest.raises(ValueError):
        S.parse_hsbc("<html>no next data</html>")
    assert S.parse_db_rss("<rss><channel></channel></rss>") == []


def test_match_dict_and_macro():
    rules, ai, allowed = S.load_rules(os.path.join(os.path.dirname(FX), "..", S.KW_FILE))
    items = S.parse_db_rss(read("db_rss.xml")) + S.parse_ms(read("ms_insights.html"))
    S.match_themes(items, rules, ai, allowed, llm=None)
    by = {x["title"]: x for x in items}
    assert by["Structured Thoughts: Fund Flows, K shapes and Datacenters"]["themes"] == ["AI資本支出"]
    assert "低軌衛星" in by["Conference Insights: Thoughts from our Global Space and Defense Tech Summit"]["themes"]
    assert by["What Happens When AI Enters the Physical World?"]["themes"] == ["人形機器人"]
    assert by["FX hedging in a changing macro world"]["themes"] == []                  # 純總經不計分
    assert by["What’s Driving Healthcare Growth?"]["match"] == "none"


def test_gemini_only_for_ai_titles_and_only_allowed_names():
    rules, ai, allowed = S.load_rules(os.path.join(os.path.dirname(FX), "..", S.KW_FILE))

    class L:
        n = 0

        def ask_json(self, system, user, only=None):
            L.n += 1
            return {"themes": ["HBM", "不存在的題材"]}, "gemini"
    items = [{"source": "ms", "title": "How AI agents change software", "url": "u1", "summary": ""},
             {"source": "ms", "title": "Interest rates outlook", "url": "u2", "summary": ""}]
    calls = S.match_themes(items, rules, ai, allowed, llm=L(), max_calls=20)
    assert calls == 1 and L.n == 1                                          # 總經標題不問 Gemini
    assert items[0]["themes"] == ["HBM"] and items[0]["match"] == "gemini"  # 清單外的名稱被丟掉
    assert items[1]["themes"] == []
    items = [{"source": "ms", "title": "AI %d" % i, "url": "x%d" % i, "summary": ""} for i in range(30)]
    assert S.match_themes(items, rules, ai, allowed, llm=L(), max_calls=20) == 20   # 每天最多 20 次


def _it(src, d, themes):
    return {"source": src, "date": d, "themes": themes, "title": "t", "url": "u-%s-%s" % (src, d)}


def test_theme_heat_surge_rules():
    today = D(2026, 11, 28)
    hist = [_it("db", "2026-11-25", ["CPO"]), _it("ms", "2026-11-20", ["CPO"]), _it("ms", "2026-11-26", ["CPO"]),
            _it("db", "2026-10-01", ["CPO"]),                           # 基準期 1 篇 → 60 天換算 14 天 = 0.23
            _it("hsbc", "2026-11-27", ["HBM"]), _it("hsbc", "2026-11-26", ["HBM"]),   # 只有 1 家 → 不是 surge
            _it("ms", None, ["液冷"])]                                     # 日期不明 → 不計
    h = {x["theme"]: x for x in S.theme_heat(hist, today)}
    assert h["CPO"]["mentions_14d"] == 3 and h["CPO"]["banks_14d"] == 2 and h["CPO"]["surge"] is True
    assert h["CPO"]["baseline_60d_per14d"] == round(1 / (60 / 14), 2) and h["CPO"]["banks"] == ["DB", "MS"]
    assert h["HBM"]["surge"] is False and "液冷" not in h
    # 基準高:2 家但篇數沒有 ≥ 2 × 基準 → 不是 surge
    hist2 = [_it("db", "2026-11-25", ["ASIC"]), _it("ms", "2026-11-24", ["ASIC"])] + \
            [_it("db", "2026-%02d-%02d" % (10, d), ["ASIC"]) for d in range(1, 29)]
    assert {x["theme"]: x for x in S.theme_heat(hist2, today)}["ASIC"]["surge"] is False


class FakeFetcher:
    def __init__(self, broken=()):
        self.broken = set(broken)

    def get(self, url):
        if any(b in url for b in self.broken):
            raise RuntimeError("HTTP 404 %s" % url)
        if "dbresearch" in url:
            return read("db_rss.xml")
        if "morganstanley" in url:
            return read("ms_insights.html")
        return read("hsbc_insights.html")


def _base(tmp_path):
    shutil.copy(os.path.join(os.path.dirname(FX), "..", S.KW_FILE), str(tmp_path / S.KW_FILE))
    return str(tmp_path)


def test_run_isolates_failures_no_duplicates_and_stale(tmp_path):
    base = _base(tmp_path)
    urls = {"db": ["https://www.dbresearch.com/feed"], "ms": ["https://www.morganstanley.com/insights"],
            "hsbc": ["https://www.business.hsbc.com/en-gb/insights"]}
    now = dt.datetime(2026, 11, 28, 13, 30, tzinfo=S.TPE)
    o = S.run(FakeFetcher(), now, None, base, urls)
    assert {k: v["status"] for k, v in o["sources"].items()} == {"db": "ok", "ms": "ok", "hsbc": "ok"}
    assert o["version"] == "v2026-11-28-src7"
    # 第一次執行:MS 舊卡片日期不明,不計熱度
    assert all(x["date"] is None for x in o["items"] if x["source"] == "ms")
    # 重跑不產生重複
    S.run(FakeFetcher(), now, None, base, urls)
    h = json.load(open(os.path.join(base, S.HIST), encoding="utf-8"))
    ids = [x["id"] for x in h["items"]]
    assert len(ids) == len(set(ids)) == 10
    # MS 壞掉:DB、HSBC 照常;連續 3 天 → stale
    for i, day in enumerate((29, 30, 1)):
        n = dt.datetime(2026, 11 if day > 1 else 12, day, 13, 30, tzinfo=S.TPE)
        o = S.run(FakeFetcher(broken=["morganstanley"]), n, None, base, urls)
        assert o["sources"]["db"]["status"] == "ok" and o["sources"]["hsbc"]["status"] == "ok"
        assert o["sources"]["ms"]["status"] == ("stale" if i == 2 else "fail")
    # 恢復後回到 ok
    o = S.run(FakeFetcher(), dt.datetime(2026, 12, 2, 13, 30, tzinfo=S.TPE), None, base, urls)
    assert o["sources"]["ms"]["status"] == "ok"


def test_new_ms_card_after_first_run_gets_first_seen_date(tmp_path):
    base = _base(tmp_path)
    urls = {"ms": ["https://www.morganstanley.com/insights"]}
    S.run(FakeFetcher(), dt.datetime(2026, 11, 28, 13, 30, tzinfo=S.TPE), None, base, urls)

    class F2(FakeFetcher):
        def get(self, url):
            return read("ms_insights.html").replace("</body>", '<a class="card-block__card" aria-label="HBM supply tightens" href="/insights/articles/hbm-new"></a></body>')
    o = S.run(F2(), dt.datetime(2026, 11, 29, 13, 30, tzinfo=S.TPE), None, base, urls)
    new = [x for x in o["items"] if x["url"].endswith("/hbm-new")][0]
    assert new["date"] == "2026-11-29" and new["date_estimated"] and new["themes"] == ["HBM"]
    assert "_text" not in new


# ------------------------------------------------------------------ daily_digest 整合
def test_digest_src7_only_adds_bonus_never_triggers(monkeypatch):
    import daily_digest as DG
    now = dt.datetime.now()
    s7 = {"generated_at": now.astimezone().isoformat(timespec="seconds"), "label": "投行公開觀點(非完整研究報告)",
          "theme_heat": [{"theme": "液冷", "surge": True, "banks": ["DB", "MS"], "mentions_14d": 3, "banks_14d": 2, "examples": []},
                         {"theme": "HBM", "surge": True, "banks": ["DB", "HSBC"], "mentions_14d": 2, "banks_14d": 2, "examples": []}]}
    event = {"stocks": [{"code": "1111", "sources": ["cnyes", "mops"], "themes": ["液冷"], "hit_count": 1},
                        {"code": "2222", "sources": ["cnyes", "mops"], "themes": ["CoWoS"], "hit_count": 1},
                        {"code": "3333", "sources": ["cnyes"], "themes": ["HBM"], "hit_count": 1}]}   # 只有 1 種來源 → 不進 A
    files = {"event_theme_raw.json": event, "sellside_insights.json": s7}
    monkeypatch.setattr(DG, "load_json", lambda p: files.get(p))
    d = DG.build_digest()
    a = {r["code"]: r for r in d["A_multi_source_resonance"]}
    assert set(a) == {"1111", "2222"}                                     # src7 不會讓 3333 單獨進 A 區
    assert a["1111"]["sellside"] == ["液冷"] and a["1111"]["sellside_bonus"] == 0.5
    assert a["2222"]["sellside_bonus"] == 0
    assert [r["code"] for r in d["A_multi_source_resonance"]][0] == "1111"   # 同來源數時,有投行加分的排前面
    h = d["H_sellside"]
    assert {x["theme"] for x in h["surge"]} == {"液冷", "HBM"} and "非完整研究報告" in h["label"]
    # 超過 3 天沒更新 → 不加分
    s7["generated_at"] = (now - dt.timedelta(days=5)).astimezone().isoformat(timespec="seconds")
    d = DG.build_digest()
    assert all(r["sellside_bonus"] == 0 for r in d["A_multi_source_resonance"])


# ------------------------------------------------------------------ 2026-12-28:MS 改版(href 在前、class 多值)與 0 筆診斷
def test_parse_ms_attr_order_and_multi_class():
    page = ('<html><a href="/insights/articles/a1" data-x="1" class="foo card-block__card bar" aria-label="Card One">x</a>'
            "<a aria-label='Card Two' class='card-block__card' href='/insights/articles/a2'></a>"
            '<a class="card-block__card ms1" href="/insights/articles/a3"><h3 class="card-block__title ms1-card">  Card <span>Three</span> </h3></a>'
            '<a class="card-block__cardx" href="/insights/articles/no" aria-label="Not a card"></a></html>')
    out = S.parse_ms(page)
    assert [x["title"] for x in out] == ["Card One", "Card Two", "Card Three"]
    assert out[0]["url"] == "https://www.morganstanley.com/insights/articles/a1"


def test_run_zero_hits_records_error_and_dumps_page(tmp_path):
    base = _base(tmp_path)
    urls = {"ms": ["https://www.morganstanley.com/insights"]}

    class Z(FakeFetcher):
        def get(self, url):
            return "<html><head><title>Morgan Stanley | Insights redesigned</title></head><body>" + "x" * 5000 + "</body></html>"
    o = S.run(Z(), dt.datetime(2026, 12, 16, 13, 30, tzinfo=S.TPE), None, base, urls)
    ms = o["sources"]["ms"]
    assert ms["status"] != "ok" and ms["errors"] is not None
    assert ms["errors"][0].startswith("0 筆:頁面 ") and "Insights redesigned" in ms["errors"][0]
    dump = open(os.path.join(base, "fixtures", "src7", "_last_ms_zero.html"), encoding="utf-8").read()
    assert len(dump) == 3000 and dump.startswith("<html><head><title>Morgan Stanley")
