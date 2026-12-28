# -*- coding: utf-8 -*-
"""2026-12-28 券商覆蓋保險:代號表驗證(1210 早報檔名、0907 日期誤判)"""
import daily_digest as DG


def _names():
    cn, err = DG.load_code_names()
    assert err is None and cn
    return cn


def test_rejects_morning_report_date_and_non_code():
    cov = [
        {"code": "1210", "recentBrokerCount": 4, "recentBrokers": ["國票"] * 4,
         "sampleTitles": ["1210國票早報-2357 華碩、2634 漢翔.pdf", "1210國票早報-3443 創意.pdf"]},
        {"code": "0907", "recentBrokerCount": 3, "recentBrokers": ["兆豐", "富邦", "永豐"],
         "sampleTitles": ["永豐-Semicon Taiwan 2026-20260907.pdf",
                          "9F4B615FA69EEBDECCA95D94F71802E9EBE077A4_兆豐-SEMICON Taiwan 2026-20260907.pdf"]},
        {"code": "2002", "recentBrokerCount": 3, "recentBrokers": ["元大", "凱基", "國票"],
         "sampleTitles": ["元大-2002 中鋼-20261201.pdf", "中鋼(2002)公司速報：凱基_1203.pdf"]},
        {"code": "3081", "recentBrokerCount": 3, "recentBrokers": ["國票", "富邦", "福邦"],
         "sampleTitles": ["6580BFC3BD8AC7389B9EFA50F5C67C093E8AC4BA_聯亞(3081)公司速報：富邦_0813.pdf",
                          "630309467720516317_福邦-3081 聯亞、5483 中美晶-20260904.pdf"]},
    ]
    keep, rej = DG.validate_broker_coverage(cov, _names())
    assert [c["code"] for c in keep] == ["2002", "3081"]
    assert {r["code"]: r["reason"] for r in rej} == {"1210": "樣本檔名只在開頭出現代號、後面沒接對應名稱",
                                                    "0907": "代號不在上市櫃代號表"}


def test_code_at_start_followed_by_name_is_kept():
    cn = _names()
    keep, rej = DG.validate_broker_coverage(
        [{"code": "1210", "recentBrokerCount": 3, "sampleTitles": ["1210大成-元大-20261201.pdf"]}], cn)
    assert [c["code"] for c in keep] == ["1210"] and rej == []


def test_build_digest_moves_rejected_out_of_a_and_c(tmp_path, monkeypatch):
    import json
    import os
    import shutil
    src = os.path.dirname(os.path.abspath(__file__))
    for d in ("af_data", "ohlc_full"):
        os.makedirs(tmp_path / d, exist_ok=True)
    shutil.copy(os.path.join(src, DG.COMPANY_TABLE), tmp_path / DG.COMPANY_TABLE)
    shutil.copy(os.path.join(src, DG.NAME_TABLE), tmp_path / DG.NAME_TABLE)
    json.dump({"coverage": [
        {"code": "1210", "recentBrokerCount": 4, "recentBrokers": ["國票"], "surge": True,
         "sampleTitles": ["1210國票早報-2357 華碩.pdf"]},
        {"code": "3081", "recentBrokerCount": 3, "recentBrokers": ["國票", "富邦", "福邦"], "surge": True,
         "sampleTitles": ["福邦-3081 聯亞-20260904.pdf"]}]},
        open(tmp_path / "broker_coverage.json", "w", encoding="utf-8"), ensure_ascii=False)
    monkeypatch.chdir(tmp_path)
    d = DG.build_digest()
    assert [c["code"] for c in d["C_broker_coverage"]] == ["3081"]
    assert [r["code"] for r in d["C_broker_coverage_rejected"]] == ["1210"]
    assert all(r.get("code") != "1210" for r in d["A_multi_source_resonance"])
