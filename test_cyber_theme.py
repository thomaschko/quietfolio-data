# -*- coding: utf-8 -*-
"""規格 §9 驗收句 + 代號驗證 + 整體流程(v2026-12-02-cyber)"""
import datetime as dt
import json
import os
import shutil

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
              names=names)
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
