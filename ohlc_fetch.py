# -*- coding: utf-8 -*-
"""共識策略回測用的日 K(開高低收)—— v2026-11-30-csbt

只用既有來源(不新增):
- 上市:證交所 MI_INDEX(price_stage.py 每天已在用),加 &date= 逐日補;一次拿到全部上市股的開高低收。
- 上櫃:櫃買 st43_result.php 個股月資料(price_stage.py 的補抓已在用),只抓回測需要的上櫃股。

輸出 ohlc_hist/{code}.json = {"YYYYMMDD": [open, high, low, close, volume(股), value(元)]}
     ohlc_hist/_state.json  = {"twse_dates": [...], "tpex_done": {code: ["YYYYMM", ...]}, "market": {code: "TWSE"|"TPEx"}}
只存回測宇宙(驗證台帳 + 每日共識歷史裡出現過的股票),不存全市場。
缺資料就留空,不插補。
"""
import datetime as dt
import glob
import json
import os
import re
import sys
import time

import requests

from price_stage import _get_json, _num, _parse_row_date, UA

VERSION = "v2026-11-30-csbt"
OUT_DIR = "ohlc_hist"
STATE = os.path.join(OUT_DIR, "_state.json")
START = "20260801"          # 第一個訊號 9/22 往前留 MA20 / ATR14 / 10 日前低的空間
TWSE_GAP = 3.0              # 證交所約每 5 秒 3 次的限制 → 3 秒一次
TPEX_GAP = 1.5
TPEX_DEAD_STREAK = 6
TWSE_DEAD_STREAK = 5
MI_INDEX_URLS = ["https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALL",
                 "https://www.twse.com.tw/exchangeReport/MI_INDEX?response=json&type=ALL"]


def _load(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _dump(p, o):
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(o, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def universe(base="."):
    codes = set()
    for x in _load(os.path.join(base, "verification_ledger.json"), []):
        if re.match(r"^\d{4}$", str(x.get("code", ""))):
            codes.add(x["code"])
    for p in glob.glob(os.path.join(base, "consensus_history", "2*.json")):
        for a in _load(p, {}).get("A", []):
            if re.match(r"^\d{4}$", str(a.get("code", ""))):
                codes.add(a["code"])
    return sorted(codes)


def trading_days(base="."):
    px = _load(os.path.join(base, "theme_page", "cache", "_TAIEX.json"), {}).get("px") or []
    return [d.replace("-", "") for d, _ in px]


def parse_mi_index_ohlc(j):
    """MI_INDEX JSON → (date, {code: [o,h,l,c,vol,value]});欄位用名稱找,不寫死位置。停牌(--)的股票不收。"""
    table = None
    for t in (j.get("tables") or []):
        f = t.get("fields") or []
        if "證券代號" in f and "收盤價" in f and "開盤價" in f:
            table = t
    if table is None:
        return _parse_row_date(j.get("date")), {}
    f = table["fields"]
    ix = {k: f.index(k) for k in ("證券代號", "開盤價", "最高價", "最低價", "收盤價", "成交股數", "成交金額")}
    out = {}
    for row in table.get("data") or []:
        code = str(row[ix["證券代號"]]).strip()
        if not re.match(r"^\d{4}$", code):
            continue
        o, h, l, c = (_num(row[ix[k]]) for k in ("開盤價", "最高價", "最低價", "收盤價"))
        if not all(v and v > 0 for v in (o, h, l, c)):
            continue
        out[code] = [o, h, l, c, _num(row[ix["成交股數"]]) or 0, _num(row[ix["成交金額"]]) or 0]
    return _parse_row_date(j.get("date")), out


def parse_tpex_ohlc(j):
    """櫃買新版網站 tradingStock(個股月資料,欄位用名稱找;成交張數 → 股、仟元 → 元)。"""
    tables = j.get("tables") or []
    out = {}
    for t in tables:
        # 欄名去掉所有空白(實際回應有「日 期」這種寫法);沒有欄名時,用實測的欄位順序:
        # 日期、成交張數、成交仟元、開盤、最高、最低、收盤、漲跌、筆數(PR #111 run 2 探測:8299 2,692 張 × 1,875 ≈ 4,998,248 仟元)
        f = [re.sub(r"\s+", "", str(x)) for x in (t.get("fields") or [])]
        if not ("日期" in f and "收盤" in f):
            rows9 = [r for r in (t.get("data") or []) if len(r) >= 7]
            if not rows9:
                continue
            f = ["日期", "成交張數", "成交仟元", "開盤", "最高", "最低", "收盤", "漲跌", "筆數"][:max(len(r) for r in rows9)]
        def fx(*names):
            for n in names:
                if n in f:
                    return f.index(n)
            return None
        i_d, i_o, i_h, i_l, i_c = fx("日期"), fx("開盤"), fx("最高"), fx("最低"), fx("收盤")
        i_lot, i_ksh, i_kv, i_v = fx("成交張數"), fx("成交仟股"), fx("成交仟元"), fx("成交金額")
        for row in t.get("data") or []:
            d = _parse_row_date(str(row[i_d]).replace("/", ""))
            vals = [_num(row[i]) for i in (i_o, i_h, i_l, i_c)]
            if not d or not all(v and v > 0 for v in vals):
                continue
            vol = (_num(row[i_lot]) or 0) * 1000 if i_lot is not None else (_num(row[i_ksh]) or 0) * 1000 if i_ksh is not None else 0
            val = (_num(row[i_kv]) or 0) * 1000 if i_kv is not None else (_num(row[i_v]) or 0) if i_v is not None else 0
            out[d] = vals + [vol, val]
    return out


def parse_st43_ohlc(j):
    """櫃買 st43 個股月資料 → {date: [o,h,l,c,vol(股),value(元)]};欄位:日期、成交仟股、成交仟元、開盤、最高、最低、收盤、漲跌、筆數。"""
    rows = j.get("aaData")
    if not rows and isinstance(j.get("tables"), list) and j["tables"]:
        rows = j["tables"][0].get("data")
    out = {}
    for row in rows or []:
        d = _parse_row_date(str(row[0]).replace("/", ""))
        vals = [_num(row[i]) for i in (3, 4, 5, 6)]
        if d and all(v and v > 0 for v in vals):
            out[d] = vals + [(_num(row[1]) or 0) * 1000, (_num(row[2]) or 0) * 1000]
    return out


def fetch_mi_index(date):
    last = None
    for base in MI_INDEX_URLS:
        try:
            r = requests.get(base + "&date=" + date, headers=UA, timeout=40)
            r.raise_for_status()
            d, rows = parse_mi_index_ohlc(r.json())
            if rows:
                return d, rows
            last = "沒有個股表"
        except Exception as e:      # noqa: BLE001
            last = e
    raise RuntimeError(f"MI_INDEX {date} 失敗: {last}")


def run(base=".", today=None, sleep=time.sleep, get_mi=fetch_mi_index, get_st43=None):
    today = today or dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    state = _load(os.path.join(base, STATE), {"twse_dates": [], "tpex_done": {}, "market": {}})
    codes = universe(base)
    days = [d for d in trading_days(base) if START <= d <= today]
    store = {}

    def rec(code):
        if code not in store:
            store[code] = _load(os.path.join(base, OUT_DIR, code + ".json"), {})
        return store[code]

    # 上市:逐日 MI_INDEX
    done = set(state["twse_dates"])
    tw_new, tw_dead = 0, 0
    for d in days:
        if d in done:
            continue
        if tw_dead >= TWSE_DEAD_STREAK:      # 2026-11-30:連續失敗(多半是被限流)→ 停止本輪,下次再補
            print(f"  ⚠ MI_INDEX 連續失敗 {tw_dead} 次,本輪停止上市補抓(缺的日期下次執行再抓)")
            break
        try:
            got, rows = get_mi(d)
            tw_dead = 0
        except Exception as e:      # noqa: BLE001
            print(f"  ⚠ {e}")
            tw_dead += 1
            sleep(TWSE_GAP)
            continue
        if got != d:
            print(f"  ⚠ MI_INDEX 要 {d} 回 {got},不存")
        else:
            for c in codes:
                if c in rows:
                    rec(c)[d] = rows[c]
                    state["market"][c] = "TWSE"
            done.add(d)
            tw_new += 1
        sleep(TWSE_GAP)
    state["twse_dates"] = sorted(done)
    # 抓過上市資料、卻從沒出現在上市表的股票 → 視為上櫃(覆蓋率統計用;上櫃抓不到時也不會被算成「未知」)
    if done:
        for c in codes:
            state["market"].setdefault(c, "TPEx")

    # 上櫃:不在上市表裡的股票,逐月 st43
    def st43(code, ym):
        # 2026-11-30:舊網址 st43_result.php 回非 JSON(PR #111 run 1)→ 先用櫃買新版網站同一份個股月資料,失敗再退回舊網址
        last = None
        url_new = ("https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock"
                   f"?code={code}&date={ym[:4]}/{ym[4:6]}/01&response=json")
        try:
            rows = parse_tpex_ohlc(_get_json(url_new, verify=False, timeout=20, tries=2))
            if rows:
                return rows
        except Exception as e:      # noqa: BLE001
            last = e
        roc = f"{int(ym[:4]) - 1911}/{ym[4:6]}"
        url = ("https://www.tpex.org.tw/web/stock/aftertrading/daily_trading_info/"
               f"st43_result.php?l=zh-tw&d={roc}&stkno={code}")
        try:
            return parse_st43_ohlc(_get_json(url, verify=False, timeout=20, tries=2))
        except Exception as e:      # noqa: BLE001
            raise RuntimeError(f"新版 {last};舊版 {e}")
    get_st43 = get_st43 or st43
    months = sorted({d[:6] for d in days})
    cur = today[:6]
    dead, tp_req = 0, 0
    for c in codes:
        if state["market"].get(c) == "TWSE":
            continue
        doneM = set(state["tpex_done"].get(c, []))
        for ym in months:
            if ym in doneM or dead >= TPEX_DEAD_STREAK:
                continue
            try:
                rows = get_st43(c, ym)
                tp_req += 1
                dead = 0
            except Exception as e:      # noqa: BLE001
                dead += 1
                print(f"  ⚠ TPEx {c} {ym}: {e}")
                sleep(TPEX_GAP)
                continue
            if rows:
                state["market"][c] = "TPEx"
                rec(c).update(rows)
            if ym < cur:            # 過去月份抓過就不再抓(就算這檔當月沒交易)
                doneM.add(ym)
            sleep(TPEX_GAP)
        state["tpex_done"][c] = sorted(doneM)
    if dead >= TPEX_DEAD_STREAK:
        print(f"  ⚠ TPEx 連續失敗 {dead} 次,本輪停止上櫃補抓")

    for c, m in store.items():
        _dump(os.path.join(base, OUT_DIR, c + ".json"), m)
    state["version"] = VERSION
    _dump(os.path.join(base, STATE), state)
    print(f"[ohlc] {VERSION} 宇宙 {len(codes)} 檔、上市新增 {tw_new} 天(累計 {len(done)})、上櫃請求 {tp_req} 次、"
          f"有資料 {len([c for c in codes if os.path.exists(os.path.join(base, OUT_DIR, c + '.json'))])} 檔")
    return state


if __name__ == "__main__":
    run()
    sys.exit(0)
