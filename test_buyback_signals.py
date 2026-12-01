# -*- coding: utf-8 -*-
"""庫藏股訊號 v2026-11-30-bbsig:分類、說明解析、去重、判讀數字。說明全文用公開資訊觀測站的標準格式(第一筆真實公告上線後再核對)。"""
import json
import os

import buyback_signals as B

RES = """1.董事會決議日期:115/11/27
2.買回股份目的:維護公司信用及股東權益
3.買回股份種類:普通股
4.買回股份總金額上限(元):3,250,000,000
5.預定買回之期間:115/11/28~116/01/27
6.預定買回之數量(股):5,000,000
7.買回區間價格(元):45.00~90.00
8.買回方式:自證券集中交易市場買回"""
DONE = """1.董事會決議日期:115/09/10
2.買回股份目的：轉讓股份予員工
3.預定買回之數量(股):2,000,000
4.本次已買回股份數量(股):1,500,000
5.本次已買回股份總金額(元):90,000,000
6.本次平均每股買回價格(元):60.00
7.本次未執行完畢之原因:股價高於區間"""


def test_classify():
    assert B.classify("公告本公司董事會決議買回本公司股份") == "resolution"
    assert B.classify("公告本公司買回股份執行完畢") == "completed"
    assert B.classify("公告本公司變更買回股份期間") == "change"


def test_parse_resolution_and_completion():
    p = B.parse_body(RES)
    assert p["board_date"] == "2026-11-27" and p["purpose"] == "維護公司信用及股東權益"
    assert p["amount_cap"] == 3250000000 and p["planned_shares"] == 5000000
    assert (p["price_low"], p["price_high"]) == (45.0, 90.0) and p["period"] == ["2026-11-28", "2027-01-27"]
    d = B.parse_body(DONE)                                   # 全形冒號也要能解析
    assert d["purpose"] == "轉讓股份予員工" and d["bought_shares"] == 1500000 and d["avg_price"] == 60.0
    assert d["unfinished_reason"] == "股價高於區間"
    assert B.parse_body("沒有編號的說明")["planned_shares"] is None   # 解析不到 → null,不推估


def test_run_dedupes_and_enriches(tmp_path):
    base = str(tmp_path)
    os.makedirs(os.path.join(base, "price_history"))
    json.dump({"1234": [60.0, 1]}, open(os.path.join(base, "price_history", "20261126.json"), "w"))
    json.dump({"1234": [55.0, 1]}, open(os.path.join(base, "price_history", "20261127.json"), "w"))
    tw = [{"出表日期": "1151127", "發言日期": "1151127", "發言時間": "173000", "公司代號": "1234", "公司名稱": "測試",
           "主旨 ": "公告本公司董事會決議買回本公司股份", "符合條款": "", "事實發生日": "1151127", "說明": RES},
          {"出表日期": "1151127", "發言日期": "1151127", "發言時間": "180000", "公司代號": "5678", "公司名稱": "別的",
           "主旨 ": "公告本公司董事會重要決議", "符合條款": "", "事實發生日": "1151127", "說明": "x"}]
    get = lambda url: tw if "twse" in url else []
    o = B.run(base, get=get, sleep=lambda s: None)
    assert o["new_today"] == 1 and len(o["events"]) == 1
    e = o["events"][0]
    assert e["type"] == "resolution" and e["metrics"]["close"] == 55.0 and e["metrics"]["from_recent_high_pct"] == -8.3
    assert e["metrics"]["pos_in_range"] == round((55 - 45) / 45, 2) and "planned_pct_issued" not in e["metrics"]   # 沒有發行股數 → 不給
    o2 = B.run(base, get=get, sleep=lambda s: None)          # 重跑不重複
    assert o2["new_today"] == 0 and len(json.load(open(os.path.join(base, B.EV_FILE)))) == 1


def test_source_failure_isolated(tmp_path):
    def get(url):
        if "tpex" in url:
            raise RuntimeError("HTTP 500")
        return []
    o = B.run(str(tmp_path), get=get, sleep=lambda s: None)
    assert o["sources"]["twse"]["ok"] is True and o["sources"]["tpex"]["ok"] is False


def test_digest_buyback_summary_cross_marks(monkeypatch):
    import datetime as dt
    import daily_digest as DG
    now = dt.datetime(2026, 11, 30, 16, 30)
    bb = {"version": "v", "events": [
        {"date": "2026-11-27", "code": "1234", "type": "resolution", "title": "t"},
        {"date": "2026-11-27", "code": "9999", "type": "other", "title": "t"},
        {"date": "2026-11-01", "code": "5678", "type": "resolution", "title": "t"}]}
    monkeypatch.setattr(DG, "load_json", lambda p: {"disloc": {"items": [{"stock_id": "1234"}]}} if p == "daily.json" else None)
    s = DG.buyback_summary(bb, {"A_multi_source_resonance": [{"code": "1234"}]}, now)
    assert [e["code"] for e in s["events"]] == ["1234"] and s["events"][0]["cross"] == ["多源共振", "錯殺回檔"]


LIVE_6841 = """1.原預定買回股份總金額上限(元):705,241,833
2.原預定買回之期間:115/09/30~115/11/27
3.原預定買回之數量(股):1,714,000
4.原預定買回區間價格(元):50.00~70.00
5.本次實際買回期間:115/09/30~115/11/27
6.本次已買回股份數量(股):1,162,000
7.本次已買回股份總金額(元):58,460,200
8.本次平均每股買回價格(元):50.31
9.累積已持有自己公司股份數量(股):1,162,000
10.累積已持有自己公司股份數量占公司已發行股份總數之比率(%):1.22
11.本次未執行完畢之原因:
為兼顧市場機制及維護全體股東權益，視股價變化及成交量狀況分批買回，故未能執行完畢。
12.其他應敘明事項:
無"""


def test_live_completed_format_6841():
    """PR #113 實抓到的真實公告:「本次實際買回期間」不可被當成股數(曾解析成 115)"""
    p = B.parse_body(LIVE_6841)
    assert p["bought_shares"] == 1162000
    assert p["planned_shares"] == 1714000
    assert p["avg_price"] == 50.31 and p["bought_amount"] == 58460200
    assert p["price_low"] == 50 and p["price_high"] == 70
    assert p["period"] == ["2026-09-30", "2026-11-27"]
    assert p["held_pct_issued"] == 1.22
    assert p["unfinished_reason"].startswith("為兼顧市場機制")


LIVE_1623 = """1.董事會決議日期:115/11/30
2.買回股份目的:轉讓股份予員工
3.買回股份種類:普通股
4.買回股份總金額上限(元):3,474,598,152
5.預定買回之期間:115/12/01~116/01/31
6.預定買回之數量(股):1,500,000
7.買回區間價格(元):130.00~237.00，公司股價低於區間價格下限，將繼續買回
8.買回方式:自集中交易市場買回。
9.預定買回股份占公司已發行股份總數之比率(%):2.27
10.申報時已持有本公司股份之累積股數(股):0
11.申報前五年內買回公司股份之情形:
無買回"""


def test_live_resolution_1623_and_title_variant():
    """12/01 實抓:大東電(決議)、燁輝標題「董事會通過第二十七次買回庫藏股」也要判成開始實施"""
    p = B.parse_body(LIVE_1623)
    assert p["board_date"] == "2026-11-30" and p["planned_shares"] == 1500000
    assert (p["price_low"], p["price_high"]) == (130.0, 237.0)
    assert p["period"] == ["2026-12-01", "2027-01-31"]
    assert p["planned_pct_filed"] == 2.27 and p["held_pct_issued"] is None
    assert p["purpose"] == "轉讓股份予員工" and p["method"] == "自集中交易市場買回"
    assert B.classify_body("公告本公司董事會通過第二十七次買回庫藏股", p) == "resolution"
    assert B.classify_body("公告本公司買回股份金額達新台幣三億元以上", {}) == "other"
    assert B.classify_body("公告本公司辦理庫藏股註銷減資變更登記", p) == "change"
    assert B.classify_body("公告本公司買回庫藏股期間屆滿及執行情形", B.parse_body(LIVE_6841)) == "completed"
    ctx = {"issued": {"1623": 66000000}, "pb": {}, "bs": {"1623": {"2026-09-30": {"CashAndCashEquivalents": 500e6}}},
           "pledge": {}, "px": {}, "taiex": []}
    m = B.enrich({"code": "1623", "parsed": p}, ctx)
    assert m["planned_pct_issued"] == 2.27                    # 用公告比率
    assert m["planned_cost_max"] == 1500000 * 237
    assert m["net_cash_vs_cost"] == round(500e6 / (1500000 * 237), 2)
