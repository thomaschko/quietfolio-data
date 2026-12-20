# -*- coding: utf-8 -*-
"""全市場日 K + 法人買賣超 —— v2026-12-20-sepa(創新高動能策略用;使用者 2026-12-20 核准)

來源(都是既有程式用過的官方免費資料):
- 上市日 K:證交所 MI_INDEX(&date=,一次全部上市股)
- 上櫃日 K:櫃買中心「上櫃股票每日收盤行情」(新版網站 afterTrading/otc,失敗退回舊版 stk_wn1430_result.php)
- 法人買賣超:證交所 T86、櫃買中心三大法人日報(只抓最近 INSTI_DAYS 天,金流頁用)
只收 4 碼、非 00 開頭的股票(排除 ETF)。
規則:同一主機間隔 ≥ 3 秒(證交所)/ 1.5 秒(櫃買);連續失敗就停,下次再補;缺資料留空不插補。
輸出:
  ohlc_full/YYYY/YYYYMMDD.csv.gz        code,mkt,open,high,low,close,volume(股),value(元)(交易所原始價,還原在使用端乘 adj_factors)
  ohlc_full/insti/YYYYMMDD.csv.gz       code,foreign,trust,dealer,total(股)
  (一天一檔:每天只新增約 60KB,不重寫整月)
  ohlc_full/_state.json     {"days": {YYYYMMDD: {"twse": n, "tpex": n}}, "insti": {YYYYMMDD: {"twse": n, "tpex": n}}}
回補由新到舊(先讓最近一年可用),每次最多 MAX_DAYS 天或 TIME_BUDGET 秒。只描述,不構成買賣建議。
"""
import csv
import datetime as dt
import glob
import gzip
import io
import json
import os
import re
import sys
import time

VERSION = "v2026-12-20-sepa"
OUT = "ohlc_full"
STATE = os.path.join(OUT, "_state.json")
BACK_DAYS = 560              # 約兩年多的平日(假日由證交所回應判定;SMA200 + 52 週 + 回測期間)
INSTI_DAYS = 60
MAX_DAYS = 260
TIME_BUDGET = 50 * 60
TWSE_GAP, TPEX_GAP = 3.0, 1.5
DEAD = 6
COLS = ["code", "mkt", "open", "high", "low", "close", "volume", "value"]
ICOLS = ["code", "foreign", "trust", "dealer", "total"]
NAMES = {}                   # 抓取時順便記下股票名稱 → ohlc_full/names.json
TAIEX = {}                   # MI_INDEX 同一份回應裡的加權指數收盤 → ohlc_full/taiex.csv(審查 F4)
UA = {"User-Agent": "quietfolio-research/1.0 (+https://github.com/thomaschko/quietfolio-data)"}


def _num(x):
    s = re.sub(r"[,\s]", "", str(x if x is not None else ""))
    if s in ("", "--", "---", "-", "X", "除權息", "除息", "除權"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _load(p, d):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return d


BROKEN = {}                  # 端點(網址去掉日期參數)連續失敗次數;≥ 3 → 這次執行不再試

def _ep(url):
    return re.sub(r"(date|d)=[^&]*", "", url)


def _get_json(url, verify=True, tries=2, sleep=time.sleep):
    import requests
    if BROKEN.get(_ep(url), 0) >= 3:
        raise RuntimeError("端點這次執行已連續失敗 3 次,略過")
    last = None
    for i in range(tries):
        try:
            h = dict(UA)
            if i:
                h["Accept-Encoding"] = "identity"
            r = requests.get(url, headers=h, timeout=20, verify=verify)
            if r.status_code in (403, 429):
                raise RuntimeError(f"受限 HTTP {r.status_code}")
            r.raise_for_status()
            j = r.json()
            BROKEN[_ep(url)] = 0
            return j
        except Exception as e:          # noqa: BLE001
            last = e
            if "受限" in str(e):
                break
            sleep(3 * (i + 1))
    BROKEN[_ep(url)] = BROKEN.get(_ep(url), 0) + 1
    raise last


# ------------------------------------------------------------------ 解析
def _field_ix(fields, *names):
    f = [re.sub(r"\s+", "", str(x)) for x in fields]
    for n in names:
        for i, x in enumerate(f):
            if x == n or x.startswith(n):
                return i
    return None


def parse_taiex(j):
    """MI_INDEX 的價格指數表 →「發行量加權股價指數」收盤;找不到 → None"""
    for t in j.get("tables") or []:
        f = t.get("fields") or []
        ic = _field_ix(f, "收盤指數")
        if ic is None:
            continue
        for r in t.get("data") or []:
            if str(r[0]).strip() == "發行量加權股價指數":
                return _num(r[ic])
    return None


def parse_twse(j):
    """MI_INDEX → {code: [o,h,l,c,vol,val]}(欄位用名稱找)"""
    for t in j.get("tables") or []:
        f = t.get("fields") or []
        ix = [_field_ix(f, n) for n in ("證券代號", "開盤價", "最高價", "最低價", "收盤價", "成交股數", "成交金額")]
        if None in ix:
            continue
        inm = _field_ix(f, "證券名稱")
        out = {}
        for r in t.get("data") or []:
            code = str(r[ix[0]]).strip()
            if not re.fullmatch(r"[1-9]\d{3}", code):
                continue
            if inm is not None:
                NAMES[code] = str(r[inm]).strip()
            v = [_num(r[i]) for i in ix[1:]]
            if all(x and x > 0 for x in v[:4]):
                out[code] = v[:4] + [v[4] or 0, v[5] or 0]
        return out
    return {}


def parse_tpex(j):
    """櫃買每日收盤行情 → {code: [o,h,l,c,vol,val]};新版 tables[].fields,舊版 aaData(代號,名稱,收盤,漲跌,開盤,最高,最低,成交股數,成交金額…)"""
    rows, f = None, None
    for t in j.get("tables") or []:
        if t.get("data"):
            rows, f = t["data"], t.get("fields") or []
            break
    if rows is None:
        rows, f = j.get("aaData") or [], []
    ix = [_field_ix(f, n) for n in ("代號", "開盤", "最高", "最低", "收盤", "成交股數", "成交金額")] if f else [None]
    inm = _field_ix(f, "名稱") if f else 1
    if None in ix:
        ix, inm = [0, 4, 5, 6, 2, 7, 8], 1
    out = {}
    for r in rows:
        if len(r) <= max(ix):
            continue
        code = str(r[ix[0]]).strip()
        if not re.fullmatch(r"[1-9]\d{3}", code):
            continue
        if inm is not None and len(r) > inm:
            NAMES[code] = str(r[inm]).strip()
        v = [_num(r[i]) for i in ix[1:]]
        if all(x and x > 0 for x in v[:4]):
            out[code] = v[:4] + [v[4] or 0, v[5] or 0]
    return out


def parse_insti(j):
    """證交所 T86 / 櫃買三大法人 → {code: [foreign, trust, dealer, total]}(股;欄位用名稱找)"""
    tabs = list(j.get("tables") or [])
    if j.get("fields") and j.get("data"):
        tabs.append({"fields": j["fields"], "data": j["data"]})
    if j.get("aaData"):
        tabs.append({"fields": [], "data": j["aaData"]})
    for t in tabs:
        f = t.get("fields") or []
        ic = _field_ix(f, "證券代號", "代號")
        ifo = _field_ix(f, "外陸資買賣超股數(不含外資自營商)", "外資及陸資(不含外資自營商)-買賣超股數", "外資及陸資買賣超股數",
                        "外資及陸資-買賣超股數")
        itr = _field_ix(f, "投信買賣超股數", "投信-買賣超股數")
        ide = _field_ix(f, "自營商買賣超股數", "自營商-買賣超股數")
        ito = _field_ix(f, "三大法人買賣超股數", "三大法人買賣超股數合計")
        if None in (ic, ifo, itr, ito):
            continue
        out = {}
        for r in t.get("data") or []:
            code = str(r[ic]).strip()
            if re.fullmatch(r"[1-9]\d{3}", code):
                out[code] = [_num(r[ifo]) or 0, _num(r[itr]) or 0, (_num(r[ide]) or 0) if ide is not None else 0, _num(r[ito]) or 0]
        if out:
            return out
    return {}


# ------------------------------------------------------------------ 抓取
def _roc(d):
    return f"{int(d[:4]) - 1911}/{d[4:6]}/{d[6:]}"


HOLIDAY = "holiday"


def fetch_twse(d, get=_get_json):
    """→ {code: [...]};休市日(證交所回「沒有符合條件的資料」)→ HOLIDAY"""
    for u in (f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALL&date={d}",
              f"https://www.twse.com.tw/exchangeReport/MI_INDEX?response=json&type=ALL&date={d}"):
        try:
            j = get(u)
            if "沒有符合" in str(j.get("stat", "")):
                return HOLIDAY
            if j.get("stat", "OK") in ("OK", "ok") or j.get("tables"):
                tx = parse_taiex(j)
                if tx:
                    TAIEX[d] = tx
                return parse_twse(j)
        except Exception:               # noqa: BLE001
            continue
    raise RuntimeError(f"MI_INDEX {d} 失敗")


def fetch_tpex(d, get=_get_json):
    errs = []
    for u in (f"https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?date={d[:4]}/{d[4:6]}/{d[6:]}&type=EW&response=json",
              f"https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/stk_wn1430_result.php?l=zh-tw&d={_roc(d)}&se=EW"):
        try:
            rows = parse_tpex(get(u, verify=False))
            if rows:
                return rows
            errs.append("0 筆")
        except Exception as e:          # noqa: BLE001
            errs.append(str(e)[:60])
    raise RuntimeError(f"TPEx {d} 失敗:{errs}")


def parse_tpex_insti_csv(text):
    """櫃買三大法人 CSV(GAS InstitutionalConsensus.js 核對過的欄位,24 欄):
    0 代號 | 4 外資及陸資(不含外資自營商)買賣超 | 13 投信買賣超 | 22 自營商(合計)買賣超 | 23 三大法人合計"""
    out = {}
    for r in csv.reader(io.StringIO(text)):
        if len(r) < 24:
            continue
        code = r[0].strip()
        if re.fullmatch(r"[1-9]\d{3}", code):
            out[code] = [_num(r[4]) or 0, _num(r[13]) or 0, _num(r[22]) or 0, _num(r[23]) or 0]
    return out


def _get_text(url, verify=True):
    import requests
    if BROKEN.get(_ep(url), 0) >= 3:
        raise RuntimeError("端點這次執行已連續失敗 3 次,略過")
    try:
        r = requests.get(url, headers=UA, timeout=20, verify=verify)
        r.raise_for_status()
        BROKEN[_ep(url)] = 0
        return r.content.decode("cp950", errors="replace")
    except Exception:
        BROKEN[_ep(url)] = BROKEN.get(_ep(url), 0) + 1
        raise


def fetch_insti(d, get=_get_json, get_text=_get_text):
    tw = parse_insti(get(f"https://www.twse.com.tw/rwd/zh/fund/T86?date={d}&selectType=ALLBUT0999&response=json"))
    tp = {}
    try:
        tp = parse_tpex_insti_csv(get_text(
            f"https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&se=AL&t=D&d={_roc(d)}&o=csv",
            verify=False))
    except Exception as e:              # noqa: BLE001
        print(f"  ⚠ 上櫃法人 {d}: {str(e)[:80]}")
    return tw, tp


# ------------------------------------------------------------------ 儲存
def _day_path(base, d, kind="ohlc"):
    return os.path.join(base, OUT, d[:4], d + ".csv.gz") if kind == "ohlc" else os.path.join(base, OUT, "insti", d + ".csv.gz")


def _read_csv(p):
    if not os.path.exists(p):
        return []
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return list(csv.reader(f))[1:]


def _write_csv(p, header, rows):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(sorted(rows))
    with gzip.open(p, "wt", encoding="utf-8", compresslevel=9) as f:
        f.write(buf.getvalue())


def _fmt(x):
    """整數(成交量、金額、股數)不用科學記號;價格最多 4 位小數"""
    if isinstance(x, float):
        return str(int(x)) if x.is_integer() else ("%.4f" % x).rstrip("0").rstrip(".")
    return str(x)


def store_day(base, d, rows_by_mkt):
    rows = [[code, mkt] + [_fmt(x) for x in v] for mkt, rs in rows_by_mkt.items() for code, v in rs.items()]
    _write_csv(_day_path(base, d), COLS, rows)


def read_day(base, d):
    """→ {mkt: {code: [o,h,l,c,vol,val]}}"""
    out = {}
    for r in _read_csv(_day_path(base, d)):
        out.setdefault(r[1], {})[r[0]] = [float(x) for x in r[2:8]]
    return out


def store_insti(base, d, tw, tp):
    rows = [[code] + [_fmt(x) for x in v] for rs in (tw, tp) for code, v in rs.items()]
    _write_csv(_day_path(base, d, "insti"), ICOLS, rows)


def _day_files(base, sub):
    pat = os.path.join(base, OUT, sub, "[0-9]" * 8 + ".csv.gz")
    return sorted(glob.glob(pat))


def load_ohlc(base=".", since=None):
    """→ {code: {"mkt": ..., "rows": [(date, o, h, l, c, vol, val)]}}(依日期排序;交易所原始價)"""
    out = {}
    for p in _day_files(base, "[0-9]" * 4):
        d = os.path.basename(p)[:8]
        if since and d < since:
            continue
        for r in _read_csv(p):
            s = out.setdefault(r[0], {"mkt": r[1], "rows": []})
            s["rows"].append((d,) + tuple(float(x) for x in r[2:8]))
    for s in out.values():
        s["rows"].sort()
    return out


def load_taiex(base="."):
    p = os.path.join(base, OUT, "taiex.csv")
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return {r[0]: float(r[1]) for r in list(csv.reader(f))[1:] if len(r) > 1}


def save_taiex(base, new):
    old = load_taiex(base)
    old.update(new)
    os.makedirs(os.path.join(base, OUT), exist_ok=True)
    with open(os.path.join(base, OUT, "taiex.csv"), "w", encoding="utf-8") as f:
        f.write("date,close\n" + "".join(f"{d},{_fmt(v)}\n" for d, v in sorted(old.items())))


def load_insti(base=".", since=None):
    out = {}
    for p in _day_files(base, "insti"):
        d = os.path.basename(p)[:8]
        if since and d < since:
            continue
        for r in _read_csv(p):
            out.setdefault(r[0], []).append((d,) + tuple(float(x) for x in r[1:5]))
    for v in out.values():
        v.sort()
    return out


# ------------------------------------------------------------------ 主流程
def trading_days(base=".", now=None):
    """候選日 = 近 BACK_DAYS 個平日(國定假日由證交所回應判定為 holiday,記在 state)"""
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    out, d = [], now.date()
    while len(out) < BACK_DAYS:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= dt.timedelta(days=1)
    return out[::-1]


def run(base=".", now=None, sleep=time.sleep, ftw=fetch_twse, ftp=fetch_tpex, fin=fetch_insti, max_days=MAX_DAYS, budget=TIME_BUDGET):
    print(f"[ohlc_full] {VERSION}")
    t0 = time.time()
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    st = _load(os.path.join(base, STATE), {"days": {}, "insti": {}})
    days = [d for d in trading_days(base, now) if d <= now.strftime("%Y%m%d")]
    # 今天收盤資料約 14:30~16:00 才齊 → 16:00 前不抓今天
    if days and days[-1] == now.strftime("%Y%m%d") and now.hour < 16:
        days = days[:-1]
    want = days[-BACK_DAYS:][::-1]                       # 由新到舊
    todo = [d for d in want if not st["days"].get(d, {}).get(HOLIDAY)
            and not (st["days"].get(d, {}).get("twse") and st["days"].get(d, {}).get("tpex"))]
    print(f"  交易日 {len(want)} 天,已完成 {len(want) - len(todo)},這次最多 {max_days}")
    dead = {"twse": 0, "tpex": 0}
    n = 0
    for d in todo:
        if n >= max_days or time.time() - t0 > budget or (dead["twse"] >= DEAD and dead["tpex"] >= DEAD):
            break
        rec = dict(st["days"].get(d) or {})
        got = {}
        for mkt, fn, gap in (("twse", ftw, TWSE_GAP), ("tpex", ftp, TPEX_GAP)):
            if rec.get(mkt) or dead[mkt] >= DEAD:
                continue
            try:
                rows = fn(d)
                if rows == HOLIDAY:
                    rec = {HOLIDAY: True}
                    break
                if rows:
                    got[mkt.upper() if mkt == "twse" else "TPEx"] = rows
                    rec[mkt] = len(rows)
                    dead[mkt] = 0
                else:
                    dead[mkt] += 1
            except Exception as e:      # noqa: BLE001
                dead[mkt] += 1
                print(f"  ⚠ {d} {mkt}: {str(e)[:100]}")
            sleep(gap)
        if rec.get(HOLIDAY):
            st["days"][d] = rec
        elif got:
            have = read_day(base, d)          # 已存的另一市場保留
            have.update(got)
            store_day(base, d, have)
            st["days"][d] = rec
        n += 1
    # 法人:最近 INSTI_DAYS 天
    tdays = [d for d in days if not st["days"].get(d, {}).get(HOLIDAY)]
    itodo = [d for d in tdays[-int(os.environ.get("OHLC_INSTI_DAYS", INSTI_DAYS)):][::-1] if not st["insti"].get(d, {}).get("twse")]
    idead = 0
    for d in itodo:
        if time.time() - t0 > budget or idead >= DEAD:
            break
        try:
            tw, tp = fin(d)
            if tw:
                store_insti(base, d, tw, tp)
                st["insti"][d] = {"twse": len(tw), "tpex": len(tp)}
                idead = 0
            else:
                idead += 1
        except Exception as e:          # noqa: BLE001
            idead += 1
            print(f"  ⚠ 法人 {d}: {str(e)[:100]}")
        sleep(TWSE_GAP)
    os.makedirs(os.path.join(base, OUT), exist_ok=True)
    if TAIEX:
        save_taiex(base, TAIEX)
    if NAMES:
        nm = _load(os.path.join(base, OUT, "names.json"), {})
        nm.update(NAMES)
        with open(os.path.join(base, OUT, "names.json"), "w", encoding="utf-8") as f:
            json.dump(nm, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    with open(os.path.join(base, STATE), "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    done = [d for d in want if st["days"].get(d, {}).get("twse") and st["days"].get(d, {}).get("tpex")]
    hol = sum(1 for d in want if st["days"].get(d, {}).get(HOLIDAY))
    print(f"  這次處理 {n} 天;兩市場都齊 {len(done)}/{len(want) - hol} 個交易日(休市 {hol} 天,最早 {min(done) if done else '-'});"
          f"法人 {len(st['insti'])} 天;連續失敗 {dead};耗時 {int(time.time() - t0)} 秒")
    return {"done": len(done), "want": len(want) - hol, "dead": dead}


if __name__ == "__main__":
    md = int(os.environ.get("OHLC_MAX_DAYS", MAX_DAYS))
    run(max_days=md)
    sys.exit(0)
