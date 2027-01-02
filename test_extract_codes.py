# -*- coding: utf-8 -*-
"""2027-01-02:extract_codes 三種誤配修正(A 年份、B 名稱包含、C 兩字常用詞),句子取自 1/1 雷達 log"""
import event_theme_radar as R

N2C = {"大成鋼": "2027", "千興": "2025", "華新": "1605", "華新科": "2492", "聯發": "1459", "聯發科": "2454",
       "聯合": "4129", "禾伸堂": "3026", "國巨": "2327", "嘉晶": "3016", "東典光電": "6588", "華碩": "2357",
       "台積電": "2330", "台積": "2330"}

# log 截斷在「明(2」,依新聞慣用寫法補完
S_2027 = "〈焦點股〉矽晶圓價格看漲+跌深反彈 嘉晶漲停、漢磊衝上半根漲停板 嘉晶(3016-TW)全面調漲明(2027)年報價"
S_2025 = "光通訊濾光片廠東典光電(6588-TW)去(2025)年虧損,今(2026)年轉盈"
S_HUAXIN = "〈2026封關〉AI需求帶旺被動元件族群 禾伸堂漲逾2倍 國巨、華新科同步走揚"
S_MTK = "〈2026封關〉AI ASIC需求爆發 創意飆逾220%登股后 聯發科大漲逾1.6倍"
S_UN = "聯合國各國抨擊美國空襲古巴 川普陷入外交孤立 古巴研發的攻擊型無人機與飛彈設施。聯合國"


def test_a_year_in_parens_not_code():
    assert "2027" not in R.extract_codes(S_2027, N2C)
    h = R.extract_codes(S_2025, N2C)
    assert "2025" not in h and "2026" not in h
    assert R.extract_codes("千興(2025)公告", N2C) == {"2025": 2}          # 真的股號照收
    assert R.extract_codes("大成鋼(2027)年報", N2C).get("2027") != 2      # 後接「年」→ 不是股號


def test_b_longest_name_masks_shorter():
    h = R.extract_codes(S_HUAXIN, N2C)
    assert "1605" not in h and "2492" in h
    h = R.extract_codes(S_MTK, N2C)
    assert "1459" not in h and "2454" in h
    assert "2330" in R.extract_codes("台積電先進製程", N2C)


def test_c_united_nations_excluded():
    assert "4129" not in R.extract_codes(S_UN, N2C)


def test_c_two_char_needs_code_in_sentence(monkeypatch):
    monkeypatch.setattr(R, "TWO_CHAR_REQUIRE_CODE", True)
    assert "1605" not in R.extract_codes("華新明年1月304不銹鋼每公噸漲1000元", N2C)
    assert R.extract_codes("華新1605明年1月漲價", N2C).get("1605") == 1
    assert "2327" not in R.extract_codes(S_HUAXIN, N2C)
    monkeypatch.setattr(R, "TWO_CHAR_REQUIRE_CODE", False)
    assert "1605" in R.extract_codes("華新明年1月304不銹鋼每公噸漲1000元", N2C)
    assert "2327" in R.extract_codes(S_HUAXIN, N2C)
    # 開關關掉時,五個誤配一樣不會出現
    for s, bad in ((S_2027, "2027"), (S_2025, "2025"), (S_HUAXIN, "1605"), (S_MTK, "1459"), (S_UN, "4129")):
        assert bad not in R.extract_codes(s, N2C)


def test_single_company_name_not_strict():
    # new_theme_discovery:Gemini 回傳的單一公司名稱
    assert R.extract_codes("國巨", N2C, strict_short=False) == {"2327": 1}
    assert R.extract_codes("聯發科", N2C, strict_short=False) == {"2454": 1}
