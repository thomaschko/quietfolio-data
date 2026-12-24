# -*- coding: utf-8 -*-
"""規格 §9 驗收句 + 代號驗證 + 整體流程(v2026-12-22-cyber)"""
import datetime as dt
import json
import os
import shutil

import pytest

import cyber_theme as C
import theme_groups as TG

CFG = json.load(open(os.path.join(os.path.dirname(__file__), "config", "themes", "cybersecurity.json"), encoding="utf-8"))
CIDX = {"2890": ["永豐金", "永豐銀行", "永豐銀", "永豐金控"], "2330": ["台積電"], "3230": ["錦明"]}


def sc(text):
    return TG.score_article(text, CFG, TG.Matcher(), CIDX)


def test_1_pqc_nist_puhong():
    r = sc("普鴻 13 項 PQC 演算法通過 NIST 認證")
    assert "G02_pqc" in r["groups"] and r["groups"]["G02_pqc"]["score"] > 0
    assert r["stock_hits"].get("6590", {}).get("G02_pqc", 0) > 0
    assert "6590" in r["mentioned"]


def test_2_winbond_dram_not_g07():
    r = sc("華邦電 DRAM 報價上漲")
    assert "G07_security_chip" not in r["groups"]
    assert "2344" not in r["stock_hits"]


def test_3_winbond_pqc_nor_flash():
    r = sc("華邦推出具 PQC 的 NOR Flash 安全快閃記憶體")
    assert "G07_security_chip" in r["groups"] and "G10_pqc_network_finance" in r["groups"]
    assert r["stock_hits"]["2344"]["G07_security_chip"] > 0


def test_4_hot_bot_no_ot_soc():
    r = sc("HOT 新聞：BOT 機器人")
    assert r["groups"] == {}
    m = TG.Matcher()
    assert not m.has("OT", "HOT 新聞") and not m.has("OT資安", "BOT資安") and m.has("OT資安", "強化 OT 資安")
    assert not m.has("SOC", "SOCKET") and m.has("SOC", "設立 SOC 監控")


def test_5_bank_hacked_victim():
    r = sc("永豐銀行遭駭，個資外洩")
    assert r["groups"]["G05_incident"]["score"] > 0
    assert [v["code"] for v in r["victims"]] == ["2890"]


def test_6_jinming_penalty():
    r = sc("錦明涉偽造產地遭羈押")
    assert r["groups"]["G11_nonred_drone"]["score"] < 0
    # 無關新聞裡的「搜索」「羈押」不扣題材分
    assert "G11_nonred_drone" not in sc("檢調搜索詐騙集團據點")["groups"]


def test_7_rotation():
    r = sc("大盤重挫，資金轉進資服族群")
    assert r["groups"]["G09_si_rotation"]["score"] > 0
    g = r["groups"]["G09_si_rotation"]["score"]
    ok, note = C.rotation_flag(-3.0, g, [0.1] * 20)
    assert ok and note is None
    assert C.rotation_flag(-1.0, g, [0.1] * 20)[0] is False       # AI 跌幅不夠
    assert C.rotation_flag(-3.0, g, [0.1] * 5)[0] is False         # 基準不足 → 不判定


def test_rules_requires_and_once_per_group():
    assert "G01_ai_security" not in sc("台積電 SOC 晶片出貨")["groups"]           # SOC 需同句含資安/監控/營運中心
    r = sc("零時差漏洞與 AI資安 成焦點。AI對抗AI 時代來臨")
    assert r["groups"]["G01_ai_security"]["score"] == 1.0                         # 每篇每組只計 1 次,取最高
    assert "G01_ai_security" in sc("資安險 與 AI資安 商品")["groups"] and sc("資安險 與 AI資安 商品")["groups"]["G01_ai_security"]["score"] < 0


def test_accumulate_and_surge():
    d0 = dt.date(2026, 12, 1)
    v = TG.accumulate(4.0, d0, 1.0, d0 + dt.timedelta(days=3), 3)
    assert abs(v - (1.0 + 4.0 * 0.5)) < 1e-9
    s = TG.surge_stats([1.0] * 19, 5)
    assert s["insufficient"]
    s = TG.surge_stats([1.0, 3.0] * 10, 6)
    assert s["ratio"] == 3.0 and s["z"] == 4.0


def test_verify_stocks():
    name2code = {"神準": "3558", "義隆": "2458", "芯鼎": "6695", "迅杰": "6243", "宏碁資訊": "6811", "普鴻": "6590"}
    code2name = {"3558": "神準", "2458": "義隆", "6695": "芯鼎", "6243": "迅杰", "6811": "宏碁資訊", "6590": "普鴻"}
    cfg = {"stocks": [{"code": "3558", "name": "神準", "code_verified": False},
                      {"code": "1234", "name": "普鴻", "code_verified": True},
                      {"code": None, "name": "宏碁資訊", "code_verified": False},
                      {"code": None, "name": "創泓科技", "code_verified": False}]}
    ok, table = C.verify_stocks(cfg, name2code, code2name)
    assert [s["code"] for s in ok] == ["3558", "6590", "6811"]
    assert [t["result"][:4] for t in table] == ["符合(原", "代號更正", "補上代號", "查無上市"]


def test_run_end_to_end(tmp_path):
    base = str(tmp_path)
    os.makedirs(os.path.join(base, "config", "themes"))
    shutil.copy(os.path.join(os.path.dirname(__file__), C.CFG_PATH), os.path.join(base, C.CFG_PATH))
    now = dt.datetime(2026, 12, 2, 17, 0, tzinfo=C.TPE)

    def search(kw, start_ts):
        if kw != "資安":
            return []
        out = []
        for i in range(25):
            day = dt.datetime(2026, 12, 2, 10, tzinfo=C.TPE) - dt.timedelta(days=i)
            if day.timestamp() >= start_ts:
                t = "中華資安 推出 AI資安 服務" if i < 1 else f"資安署 宣導第{i}則"
                out.append({"title": t, "summary": "勒索軟體攻擊頻傳", "publishAt": int(day.timestamp())})
        return out
    names = ({"中華資安": "7765", "普鴻": "6590", "永豐金": "2890"}, {"7765": "中華資安", "6590": "普鴻", "2890": "永豐金"})
    o = C.run(base, now=now, search=search, fetch4=lambda: {"cna": ["普鴻 PQC 演算法通過認證", "永豐銀行遭駭 個資外洩"]},
              names=names, pcc_get=lambda u, p: {"records": []}, sleep=lambda s: None, emerging=({}, {}, None))
    assert o["baseline_days"] == 20 and o["surge_ratio"] is not None
    gid = {g["id"]: g for g in o["groups"]}
    assert gid["G05_incident"]["today_raw"] > 0 and gid["G01_ai_security"]["today_raw"] > 0
    assert gid["G02_pqc"]["today_src4"] > 0 and gid["G02_pqc"]["today_raw"] == 0          # 23 源不進暴增分數
    codes = [b["code"] for b in o["beneficiaries"]]
    assert "7765" in codes and "6590" in codes
    assert [v["code"] for v in o["victims"]] == ["2890"] and "2890" not in codes
    assert any("輪動" in x for x in o["data_limitation"])                                  # 沒有價格資料 → 標資料限制
    h = json.load(open(os.path.join(base, C.HIST_PATH)))
    assert len(h["days"]) == C.BACKFILL_DAYS + 1


def test_victim_false_positives():
    idx = dict(CIDX, **{"3167": ["大量"], "2376": ["技嘉"]})
    r = TG.score_article("技嘉受害於記憶體缺料,毛利下滑", CFG, TG.Matcher(), idx)
    assert r["victims"] == []                                     # 沒有資安事件詞 → 不是受害者
    r = TG.score_article("駭客竊取大量資料,個資外洩", CFG, TG.Matcher(), idx)
    assert [v["code"] for v in r["victims"]] == []                # 「大量」是常用詞
    r = TG.score_article("技嘉遭駭客攻擊,部分系統停擺", CFG, TG.Matcher(), idx)
    assert [v["code"] for v in r["victims"]] == ["2376"]


# ------------------------------------------------------------------ §6b / §6b-2 / §6c
import cyber_lead as CL


def _run(tmp_path, titles, rot=False, px_days=None):
    base = str(tmp_path)
    os.makedirs(os.path.join(base, "config", "themes"), exist_ok=True)
    shutil.copy(os.path.join(os.path.dirname(__file__), C.CFG_PATH), os.path.join(base, C.CFG_PATH))
    now = dt.datetime(2026, 12, 2, 17, 0, tzinfo=C.TPE)

    def search(kw, start_ts):
        if kw != "資安":
            return []
        out = []
        for i in range(25):
            day = dt.datetime(2026, 12, 2, 10, tzinfo=C.TPE) - dt.timedelta(days=i)
            if day.timestamp() >= start_ts:
                for t in (titles if i == 0 else [f"資安署 宣導第{i}則"]):
                    out.append({"title": t, "summary": "", "publishAt": int(day.timestamp())})
        return out
    cfg = json.load(open(C.CFG_PATH, encoding="utf-8"))
    names = ({s["name"]: s["code"] for s in cfg["stocks"]}, {s["code"]: s["name"] for s in cfg["stocks"]})
    os.environ.pop("FINMIND_TOKEN", None)
    return C.run(base, now=now, search=search, fetch4=lambda: {}, names=names,
                 pcc_get=lambda u, p: {"records": []}, sleep=lambda s: None, emerging=({}, {}, None))


def test_6b2_ai_native_rank_above_resellers(tmp_path):
    o = _run(tmp_path, ["AI 代理人攻擊升溫，企業導入 AI SOC 資安監控", "零壹 代理 AI 資安 產品", "精誠 資安 事業擴大"])
    order = [b["code"] for b in o["beneficiaries"]]
    for top in ("6690", "7765", "7823"):                 # 安碁、中華資安、奧義
        assert top in order
        for low in ("3029", "6214"):                     # 零壹、精誠
            assert low not in order or order.index(top) < order.index(low)
    b = {x["code"]: x for x in o["beneficiaries"]}
    assert b["6690"]["ai_native"] and b["6690"]["purity_tier"] == "A"
    assert "6214" not in b                               # 精誠 C 級,沒有輪動訊號 → 不列入


def test_6b_tier_order_and_multiplier(tmp_path):
    o = _run(tmp_path, ["普鴻 PQC 演算法", "華邦推出具 PQC 的 NOR Flash 安全快閃記憶體"])
    tiers = [b["purity_tier"] for b in o["beneficiaries"]]
    assert tiers == sorted(tiers, key=lambda t: C.TIER_ORDER[t])
    assert "2344" not in {x["code"] for x in o["beneficiaries"]}                        # 華邦電 benefit_level=spec → 規格受惠區
    b = {x["code"]: x for x in o["spec_beneficiaries"]}
    assert abs(b["2344"]["score"] - round(b["2344"]["raw_score"] * 0.3, 2)) < 0.02     # 華邦電 N 級 × 0.3(證據 call_or_pr 不打折)
    assert o["purity_stale"] and all(x["as_of"] is None for x in o["purity_stale"])   # 沒填 as_of 的列出提醒


def test_lead_rev_accel_and_bs():
    rev = [[y, m, 100.0] for y in (2024, 2025) for m in range(1, 13)]
    rev += [[2026, m, 110.0 if m <= 9 else 150.0] for m in range(1, 12)]   # 近 3 月 +50%,前面 +10%
    rev = [r for r in rev if not (r[0] == 2024)] + [[2024, m, 100.0] for m in range(1, 13)]
    acc = CL.rev_accel(rev)
    assert acc is not None and acc > 10
    assert CL.rev_accel(rev[:10]) is None
    cache = {"bs": {"2025-09-30": {"CurrentContractLiabilities": 100.0}, "2026-09-30": {"CurrentContractLiabilities": 140.0}}}
    assert CL.bs_signal(cache, False)[0] == 20
    hw = {"rev": [[2025, 7, 10], [2025, 8, 10], [2025, 9, 10], [2026, 7, 20], [2026, 8, 20], [2026, 9, 20]],
          "bs": {"2025-09-30": {"Inventories": 30.0}, "2026-09-30": {"Inventories": 40.0}}}
    assert CL.bs_signal(hw, True)[0] == 15                # 存貨增、存貨 / 季營收 1.0 → 0.67


def test_lead_us_turned_positive():
    doc = {"FTNT": {"2026Q2": {"hw": {"n": 5, "sent": 0.1}}, "2026Q3": {"hw": {"n": 7, "sent": 0.4}}},
           "PANW": {"2026Q2": {"hw": {"n": 3, "sent": 0.5}}, "2026Q3": {"hw": {"n": 3, "sent": 0.2}}}}
    up, why = CL.us_turned_positive(doc, CL.LEAD_HW_TICKERS, "hw")
    assert up and why[0].startswith("FTNT")
    assert not CL.us_turned_positive(doc, ("PANW",), "hw")[0]


def test_us_cyber_lead_stats():
    import us_transcripts as U
    segs = [{"content": "Product revenue grew and billings were strong", "sentiment": "0.6"},
            {"content": "Our agentic AI SOC platform", "sentiment": "0.8"},
            {"content": "hardware refresh slowed", "sentiment": "-0.2"},
            {"content": "nothing here", "sentiment": "0.9"}]
    s = U.cyber_lead_stats(segs)
    assert s["hw"] == {"n": 2, "sent": 0.2} and s["ai"] == {"n": 1, "sent": 0.8}


def test_pcc_awards_winner_and_title():
    recs = [{"date": 20261130, "brief": {"type": "決標公告", "title": "116年資安監控 SOC 服務",
             "companies": {"name_key": {"中華資安國際股份有限公司": ["投標廠商:投標廠商1:廠商名稱", "決標品項:第1品項:得標廠商1:得標廠商"]}}},
             "award_amount": 4000000, "unit_name": "基隆市政府"},
            {"date": 20261130, "brief": {"type": "決標公告", "title": "資安健診",
             "companies": {"name_key": {"中華資安國際股份有限公司": ["投標廠商:投標廠商1:廠商名稱"]}}}, "award_amount": 1},   # 只投標、沒得標
            {"date": 20261130, "brief": {"type": "決標公告", "title": "辦公室清潔",
             "companies": {"name_key": {"中華資安國際股份有限公司": ["決標品項:第1品項:得標廠商1:得標廠商"]}}}, "award_amount": 1},  # 非資安
            {"date": 20260101, "brief": {"type": "決標公告", "title": "資安服務",
             "companies": {"name_key": {"中華資安國際股份有限公司": ["決標品項:第1品項:得標廠商1:得標廠商"]}}}, "award_amount": 1}]  # 太舊
    a = CL.pcc_awards(recs, "中華資安", "20260903")
    assert [x["amount"] for x in a] == [4000000]
    assert CL._query_name("奧義賽博-KY創") == "奧義賽博"


def test_pcc_lead_points(tmp_path):
    stocks = [{"code": "7765", "name": "中華資安", "groups": ["G01_ai_security"], "purity_tier": "A"}]
    rec = {"records": [{"date": 20261130, "brief": {"type": "決標公告", "title": "資安監控服務",
           "companies": {"name_key": {"中華資安國際股份有限公司": ["決標品項:第1品項:得標廠商1:得標廠商"]}}},
           "award_amount": 50_000_000, "unit_name": "X"}]}
    os.makedirs(os.path.join(str(tmp_path), CL.CACHE_DIR))
    json.dump({"rev": [[2026, m, 30_000_000.0] for m in range(1, 13)], "bs": {}, "meta": {}},
              open(os.path.join(str(tmp_path), CL.CACHE_DIR, "7765.json"), "w"))
    out, _ = CL.cyber_lead_signals(stocks, {}, dt.date(2026, 12, 2), [], {}, str(tmp_path), None,
                                   lambda u, p: rec, lambda s: None)
    assert out["7765"]["score"] == 25                       # 得標 +15、5 千萬 ≥ 年營收 3.6 億的 10% +10


def test_pcc_uses_full_name(tmp_path):
    asked = []
    def get(u, p):
        asked.append(p["query"])
        return {"records": [{"date": 20261130, "brief": {"type": "決標公告", "title": "資安監控服務",
                "companies": {"name_key": {"華電聯網股份有限公司": ["決標品項:第1品項:得標廠商1:得標廠商"]}}},
                "award_amount": 1000000, "unit_name": "X"}]}
    stocks = [{"code": "6163", "name": "華電網"}]
    out, _ = CL.pcc_signal(stocks, dt.date(2026, 12, 2), str(tmp_path), get, lambda s: None, {"6163": "華電聯網"})
    assert asked == ["華電聯網"] and len(out["6163"]) == 1
    names = CL.full_names(dt.date(2026, 12, 2), str(tmp_path),
                          lambda u: [{"公司代號": "6163", "公司名稱": "華電聯網股份有限公司"}] if "twse" in u else
                          [{"SecuritiesCompanyCode": "7765", "CompanyName": "中華資安國際股份有限公司"}])
    assert names == {"6163": "華電聯網", "7765": "中華資安國際"}


def test_anchor_before_8am(tmp_path):
    base = str(tmp_path)
    os.makedirs(os.path.join(base, "config", "themes"))
    shutil.copy(os.path.join(os.path.dirname(__file__), C.CFG_PATH), os.path.join(base, C.CFG_PATH))
    kw = dict(search=lambda k, s: [], fetch4=lambda: {}, names=({}, {}), pcc_get=lambda u, p: {"records": []}, sleep=lambda s: None)
    assert C.run(base, now=dt.datetime(2026, 12, 3, 0, 42, tzinfo=C.TPE), **kw)["date"] == "2026-12-02"
    assert C.run(base, now=dt.datetime(2026, 12, 3, 17, 30, tzinfo=C.TPE), **kw)["date"] == "2026-12-03"


# ------------------------------------------------------------------ v2026-12-06:§6b-3 ~ §6b-6 驗收
def _hits(text):
    return TG.score_article(text, CFG, TG.Matcher(), CIDX)


def test_6b3_quantum_link_no_stock_map_and_boost():
    r = _hits("Google 宣布量子糾錯突破")
    assert "G15_quantum_link" in r["groups"]
    assert not any("G15_quantum_link" in gs for gs in r["stock_hits"].values())      # 量子股 / 中華電不因 G15 加分
    qm, note = C.quantum_catalyst(CFG, 3.0, [1.0] * 20)
    assert note is None and qm == {"G02_pqc": 1.3, "G07_security_chip": 1.3, "G10_pqc_network_finance": 1.3}
    assert C.quantum_catalyst(CFG, 1.5, [1.0] * 20)[0] == {}
    assert C.quantum_catalyst(CFG, 3.0, [1.0] * 5)[1]                                   # 基準不足


def test_6b3_cert_clm():
    r = _hits("憑證效期 2027 年縮短至 100 天，企業導入 ACME 自動化")
    assert "G16_cert_clm" in r["groups"] and "8272" in r["stock_hits"]                    # 全景軟體


def test_6b3_countdown_20261204():
    cd, nxt = C.countdown_mults(CFG, dt.date(2026, 12, 4))
    assert cd["G02_pqc"]["mult"] == 1.3 and cd["G10_pqc_network_finance"]["mult"] == 1.3 and cd["G14_security_hw_platform"]["mult"] == 1.3
    assert cd["G02_pqc"]["date"] == "2027-01-01" and cd["G02_pqc"]["days"] == 28
    assert nxt["date"] == "2026-12-24"                                                  # 最近的節點是 EUDI 錢包(G20)
    assert C.countdown_mults(CFG, dt.date(2027, 1, 20))[0]["G02_pqc"]["mult"] == 1.3     # 節點過後 30 天內維持
    assert "G01_ai_security" not in cd


def test_6b4_pqc_ready_tpm_and_embedded_rule():
    r = _hits("TCG 發布 PTP 1.07，定義 PQC-ready TPM")
    assert "G17_pqc_hw_spec" in r["groups"] and "4919" in r["stock_hits"]                # 新唐(pqc_embedded、N;句中有 PQC)
    r = _hits("新唐推出 TPM 安全晶片")                                                    # G07 命中但句中沒有 PQC / 後量子 / 安全開機
    assert "G07_security_chip" in r["groups"] and "4919" not in r["stock_hits"]
    r = _hits("達發 DRAM 價格")
    assert "6526" not in r["stock_hits"]
    r = _hits("達發 50G-PON 閘道器支援 PQC")                                            # 規格原句(2026-12-05 加「閘道器」)
    assert "G10_pqc_network_finance" in r["groups"] and "6526" in r["stock_hits"]


def test_6b4_upgradable_risk_flag_and_stage_window():
    r = _hits("新款 TPM 標榜 PQC-upgradable 安全晶片")
    assert r["risk_flags"] and r["risk_flags"][0]["flag"] == "firmware_upgrade_reduces_refresh"
    st = next(x for x in CFG["stocks"] if x["code"] == "3529")                          # 力旺 ip_license + ip_royalty → long
    assert C.stock_window(st, "G07_security_chip", CFG) == "long"
    st = next(x for x in CFG["stocks"] if x["code"] == "8272")                          # 全景 service / software → medium
    assert C.stock_window(st, "G02_pqc", CFG) == "medium" and C.stock_window(st, "G03_ot_semi", CFG) == "long"


def test_6b5_accelerator():
    st = next(x for x in CFG["stocks"] if x["code"] == "3529")
    assert C.effective_tier(st, CFG) == ("C+", 0.8)
    st = next(x for x in CFG["stocks"] if x["code"] == "4919")
    assert C.effective_tier(st, CFG) == ("N", 0.3)


def test_6b6_new_groups():
    r = _hits("普鴻 PQC HSM 取得 NIST CAVP，發卡銀行導入")
    assert "G17_pqc_hw_spec" in r["groups"] and "G18_payment_pqc" in r["groups"] and "6590" in r["stock_hits"]
    assert "G18_payment_pqc" not in _hits("發卡銀行調降信用卡循環利率")["groups"]
    r = _hits("力旺 PUF 權利金年增 656%")                                                # G07 group_requires_any 加 PUF
    assert "G07_security_chip" in r["groups"] and "3529" in r["stock_hits"]
    r = _hits("凱鈿點點簽整合行動自然人憑證")
    assert "G19_e_signature" in r["groups"] and "7737" in r["stock_hits"]
    r = _hits("企業機器身分是人類 109 倍，AI 代理人需要憑證")
    assert "G21_ai_agent_identity" in r["groups"] and "G08_cloud_agent" not in r["groups"]
    assert "8272" in r["stock_hits"] and "6865" in r["stock_hits"]                      # 全景、偉康
    assert "G20_digital_wallet" not in _hits("VC 創投基金加碼新創")["groups"]
    assert "G20_digital_wallet" in _hits("發行 VC 可驗證憑證給民眾")["groups"]


def test_6b6_unlisted_entity_proxy():
    r = _hits("TWCA 推出 PQC 憑證")
    assert "G16_cert_clm" in r["groups"] and "G19_e_signature" in r["groups"]
    assert r["groups"]["G19_e_signature"].get("entity")
    assert [e["name"] for e in r["entities"]] == ["臺灣網路認證"]
    assert "G16_cert_clm" in r["stock_hits"]["8272"]                                   # 全景(G16 本身就有)
    assert _hits("NXP 第三季財報優於預期")["entities"] == []                               # 沒有資安關鍵詞同句 → 不算


def test_6b6_observe_and_emerging_tags(tmp_path):
    o = _run(tmp_path, ["凱鈿點點簽整合行動自然人憑證", "晶睿 C2PA 內容憑證 簽章 上線"])
    codes = [b["code"] for b in o["beneficiaries"]]
    assert "3454" not in codes and "3454" in [b["code"] for b in o["observe"]]            # relation_verified=false → 觀察區
    kd = next(b for b in o["spec_beneficiaries"] if b["code"] == "7737")                  # 凱鈿 benefit_level=spec
    assert "興櫃" in kd["tags"] and kd["multipliers"]["purity"] == 0.4
    assert [x["stage"] for x in o["pqc_progress"]][:3] == ["service", "software", "ip_license"]


# ------------------------------------------------------------------ §6b-7(2026-12-22 增量)
def test_6b7_g01_artex():
    assert "G01_ai_security" in _hits("駭客濫用 AI 滲透測試工具 ARTEX 竊取韓國金融業資料")["groups"]


@pytest.mark.xfail(strict=True, reason="關鍵詞表缺口:G05 沒有能命中「駭客濫用…竊取…資料」的詞(駭客攻擊/遭駭/資料外洩都不在句中);待使用者決定是否加詞")
def test_6b7_artex_g05_gap():
    assert "G05_incident" in _hits("駭客濫用 AI 滲透測試工具 ARTEX 竊取韓國金融業資料")["groups"]


def test_6b7_g24_en18031_gertec():
    r = _hits("歐盟 EN 18031 強制上路，耕興資安檢測訂單排到年底")
    assert "G24_iot_compliance" in r["groups"] and r["stock_hits"].get("6146", {}).get("G24_iot_compliance", 0) > 0


def test_6b7_vendor_victim_airoha():
    r = _hits("Airoha 藍牙晶片 RACE 協定漏洞 CVE-2025-20702")
    v = next(x for x in r["victims"] if x["code"] == "6526")
    assert v["kind"] == "vendor" and v["cve"] == ["CVE-2025-20702"] and v["penalty"] == -1.0
    assert r["stock_hits"]["6526"] == {"_victim": -1.0}
    r = _hits("達發 50G-PON 閘道器支援 PQC")                                            # 沒有 victim 詞 → 仍是規格受惠
    assert r["victims"] == [] and r["stock_hits"]["6526"].get("G10_pqc_network_finance", 0) > 0


def test_6b7_qnap_victim_and_g25():
    r = _hits("QNAP NAS 遭勒索軟體攻擊")
    assert [v["code"] for v in r["victims"]] == ["7805"]
    assert r["stock_hits"]["7805"] == {"_victim": -1.0}                                # G05 / G25 都不加分給威聯通
    r = _hits("企業導入不可變備份與 Airgap 防勒索")
    assert "G25_cyber_resilience_backup" in r["groups"]
    assert "7805" in r["stock_hits"] and "3022" in r["stock_hits"]                      # 威聯通、威強電
    assert "G25_cyber_resilience_backup" not in _hits("冷氣機備份電源")["groups"]


def test_6b7_macsec_requires_any():
    assert "G07_security_chip" not in _hits("新晶片支援 MACsec")["groups"]
    assert "G07_security_chip" in _hits("瑞昱車用乙太網路晶片支援 MACsec 加密")["groups"]


@pytest.mark.xfail(strict=True, reason="規則衝突:G07 的 group_requires_any(安全/資安/加密…)擋下規格原句;待使用者決定 MACsec 是否豁免組條件")
def test_6b7_macsec_spec_sentence_gap():
    r = _hits("瑞昱車用乙太網路晶片支援 MACsec")
    assert "G07_security_chip" in r["groups"] and r["stock_hits"].get("2379", {}).get("G07_security_chip", 0) > 0


def test_6b7_genesys_proxy_and_zyxel():
    r = _hits("安國與振生 PUF-based PQC 取得 FIPS 204 認證")
    assert "G02_pqc" in r["groups"] and "G17_pqc_hw_spec" in r["groups"]
    assert r["stock_hits"].get("8054", {}).get("G17_pqc_hw_spec", 0) > 0               # 安國(pqc_embedded,句中有 PQC)
    assert [e["name"] for e in r["entities"]] == ["振生半導體"]
    for c in ("6533", "3529"):                                                           # 8054 已有直接分,不重複 proxy
        assert c in r["stock_hits"]


def test_6b7_countdown_20271101():
    cd, nxt = C.countdown_mults(CFG, dt.date(2027, 11, 1))
    assert nxt["date"] == "2027-12-11" and nxt["days"] == 40
    for g in ("G04_regulation", "G07_security_chip", "G17_pqc_hw_spec", "G24_iot_compliance"):
        assert cd[g]["mult"] == 1.2 and cd[g]["date"] == "2027-12-11"
    est = [n for n in CFG["regulatory_countdown"] if n.get("estimated")]
    cd, nxt = C.countdown_mults(CFG, dt.date(2026, 12, 25))
    assert est and nxt["date"] == "2027-01-01" and any(x["estimated"] for x in nxt["also"] + [nxt])   # 同日含標檢局預估節點
    assert cd["G24_iot_compliance"]["estimated"] is True


# ------------------------------------------------------------------ §6b-8(受惠程度與揭露證據)
def test_6b8_removed_and_none_levels():
    codes = {s["code"] for s in CFG["stocks"]}
    assert "6870" not in codes and "6751" not in codes                                  # 騰雲、智聯服務移除
    r = TG.score_article("海華遭駭，客戶資料外洩", CFG, TG.Matcher(), dict(CIDX, **{"3694": ["海華"]}))
    assert any(v["code"] == "3694" for v in r["victims"])                               # 海華仍要標 victim(公司名索引)


def test_6b8_planet_victim_and_techman_spec():
    r = _hits("Planet 交換器 CVE 漏洞")
    assert [v["code"] for v in r["victims"]] == ["6263"]
    r = _hits("達明取得 IEC 62443-4-2")
    assert "G24_iot_compliance" in r["groups"] and "4585" in r["stock_hits"]


def test_6b8_sections_end_to_end(tmp_path):
    o = _run(tmp_path, ["歐盟 EN 18031 強制上路，耕興、海華、正基、達明 資安檢測", "達明取得 IEC 62443-4-2",
                        "Airoha 藍牙晶片 RACE 協定漏洞 CVE-2025-20702",
                        "聯發科 晶片 支援 安全開機 與 PQC 信任根"])
    lvl = {s["code"]: s.get("benefit_level") for s in CFG["stocks"]}
    top = o["beneficiaries"][:10]
    assert all(lvl[b["code"]] in ("direct", "material") for b in top)
    every = [b["code"] for b in o["beneficiaries"] + o["spec_beneficiaries"] + o["observe"]]
    assert "3694" not in every and "6546" not in every and "6870" not in every          # none / 已移除
    assert "4585" in [b["code"] for b in o["spec_beneficiaries"]]                          # 達明 → 規格受惠區
    assert "6526" not in every and [x["code"] for x in o["chip_vuln"]] == ["6526"]
    assert o["chip_vuln"][0]["cve"] == ["CVE-2025-20702"]
    mtk = next(b for b in o["spec_beneficiaries"] if b["code"] == "2454")                  # 聯發科 none_found → × 0.5
    assert mtk["multipliers"]["evidence"] == 0.5 and mtk["benefit_level"] == "spec"
    assert o["risk_notes"]                                                               # G07 / G24 今日有分數 → 附風險提醒


def test_6b8_observe_only_zhitong(tmp_path):
    o = _run(tmp_path, ["智通 AI 資安 防護 勒索軟體 攻擊 防禦 方案"])
    assert "8932" not in [b["code"] for b in o["beneficiaries"]]


def test_6b6_ec_windows_and_zyxel():
    assert "G17_pqc_hw_spec" not in _hits("EC 電商平台 雙 11 業績")["groups"]
    r = _hits("Windows 27H2 支援 PQC 安全開機，PC 廠升級嵌入式控制器")
    assert "G17_pqc_hw_spec" in r["groups"] and "4919" in r["stock_hits"] and "3014" in r["stock_hits"]   # 新唐、聯陽(聯陽只進觀察區)


@pytest.mark.xfail(strict=True, reason="關鍵詞表缺口:「PQC 需硬體重新設計」只命中 G02(PQC),G17 沒有對應詞,中磊不在 G02;待使用者決定")
def test_6b7_zyxel_g17_gap():
    r = _hits("中磊法說：PQC 需硬體重新設計")
    assert "G17_pqc_hw_spec" in r["groups"] and "5388" in r["stock_hits"]


def test_victim_name_inside_longer_name():
    cidx = {"2882": ["國泰金", "國泰銀行", "國泰銀", "國泰金控"], "6629": ["泰金"]}
    r = TG.score_article("國泰世華銀驚傳遭駭　國泰金稱成功阻擋攻擊", CFG, TG.Matcher(), cidx)
    assert [v["code"] for v in r["victims"]] == ["2882"]                                # 「泰金」在「國泰金」裡 → 不算
    r = TG.score_article("泰金遭駭客攻擊", CFG, TG.Matcher(), cidx)
    assert [v["code"] for v in r["victims"]] == ["6629"]                                # 單獨出現仍要標
