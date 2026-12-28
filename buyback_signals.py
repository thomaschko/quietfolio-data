# -*- coding: utf-8 -*-
"""庫藏股訊號 v2026-11-30-bbsig —— 追蹤公司「開始實施庫藏股」(董事會決議買回)與「執行完畢」公告。只描述,不構成買賣建議。

來源(官方 OpenAPI,只有當日、沒有歷史 → 每天累積):
  上市重大訊息 openapi.twse.com.tw/v1/opendata/t187ap04_L、上櫃 www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O
  (反脆弱 af_daily.py 已使用同一來源;這裡另存「說明」全文,解析決議內容)
實測(2026-12-01):OpenAPI 只放最近一天,D 日的公告在 D+1 早上(07:43 前)才出現、D+1 晚上 23:06 仍是 D 日
→ 每天 08:17、12:17、20:17(台北)各抓一次(含週末),依(日期、代號、主旨)去重。

判讀用的數字(只描述;查不到 → null,不推估):
  預定買回占已發行股數、買回區間價格與目前收盤的位置、近期高點回落、PB 與自身歷史位置、
  淨現金 vs 預定股數 × 區間上限(公告的「總金額上限」是法定上限,不用)、董監設質比率(> 30% 標「設質偏高」)、大盤距一年高點、本系統累積期間內的過往公告次數。
輸出:buyback_signals/events.json(全部事件,含原始說明)、buyback_signals.json(近 60 日事件 + 判讀數字)。
"""
import csv
import datetime as dt
import glob
import gzip
import json
import os
import re
import sys
import time

import requests

VERSION = "v2026-12-01-bbsig-r1"
UA = {"User-Agent": "quietfolio-bbsig/1.0 (read-only research)"}
SOURCES = [("twse", "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"),
           ("tpex", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O")]
EV_FILE = os.path.join("buyback_signals", "events.json")
OUT = "buyback_signals.json"
KEEP_DAYS = 60
TPE = dt.timezone(dt.timedelta(hours=8))
TITLE_RE = re.compile(r"買回本公司股份|買回股份|庫藏股")
PLEDGE_HIGH = 30.0


# ------------------------------------------------------------------ 解析
def _num(s):
    if s is None:
        return None
    m = re.search(r"-?[\d,]+(?:\.\d+)?", str(s))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def roc_date(v):
    """'1151127'、'115/11/27'、'2026-11-27' → 'YYYY-MM-DD'"""
    s = str(v or "").strip()
    m = re.match(r"^(\d{2,3})[/.-]?(\d{1,2})[/.-]?(\d{1,2})$", s) if not re.match(r"^\d{4}-", s) else None
    if re.fullmatch(r"\d{7}", s):
        return f"{int(s[:3]) + 1911}-{s[3:5]}-{s[5:7]}"
    if m:
        return f"{int(m.group(1)) + 1911}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    return None


def _field(keys, *names):
    low = {re.sub(r"\s+", "", k).lower(): k for k in keys}
    for n in names:
        if n.lower() in low:
            return low[n.lower()]
    return None


def classify(title):
    t = title or ""
    if re.search(r"執行完畢|期間屆滿|未執行完畢|買回.*完成", t):
        return "completed"
    if re.search(r"變更|延長|修正|更正", t):
        return "change"
    if re.search(r"決議.*買回|買回本公司股份", t):
        return "resolution"
    return "other"


def parse_items(body):
    """說明全文 → {標籤: 值}。格式為「1.標籤:值」逐行(全形 / 半形冒號都可)。"""
    out = {}
    for m in re.finditer(r"(?:^|\n)\s*\d{1,2}\s*[.、．]\s*([^:：\n]{2,40})\s*[:：]\s*([^\n]*)", body or ""):
        out[re.sub(r"\s+", "", m.group(1))] = m.group(2).strip()
    return out


def _pick_kv(items, *keys, exclude=()):
    """依 keys 的優先順序找標籤(不是依公告項目順序);標籤含 exclude 任一字的跳過。回 (標籤, 值)"""
    for x in keys:
        for k in items:
            if x in k and not any(e in k for e in exclude):
                return k, items[k]
    return None, None


def _pick(items, *keys, exclude=()):
    return _pick_kv(items, *keys, exclude=exclude)[1]


def _shares(items, *keys):
    """股數:排除期間 / 金額 / 價格 / 比率的標籤;單位寫在標籤或值裡,「張」→ × 1000"""
    k, v = _pick_kv(items, *keys, exclude=("期間", "金額", "價格", "比率", "日期"))
    n = _num(v)
    if n is not None and "張" in (k or "") + (v or "") and "股" not in (v or "") and "(股)" not in (k or ""):
        n *= 1000
    return n


def classify_body(title, parsed):
    """2026-12-01:標題寫法不一(「董事會通過第二十七次買回庫藏股」)→ 先看說明內容:
    有董事會決議日期 + 預定買回數量、沒有已買回數量 → 開始實施;有已買回數量 → 執行完畢;其他照標題判斷。"""
    t = classify(title)
    if t == "change":
        return t
    p = parsed or {}
    if p.get("bought_shares") is not None and p.get("planned_shares"):
        return "completed"
    if p.get("board_date") and p.get("planned_shares") and p.get("bought_shares") is None:
        return "resolution"
    return t


def parse_body(body):
    it = parse_items(body)
    lo = hi = None
    pr = _pick(it, "買回區間價格", "買回價格區間", "區間價格")
    if pr:
        nums = [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", pr)]
        if len(nums) >= 2:
            lo, hi = min(nums[:2]), max(nums[:2])
    period = _pick(it, "預定買回之期間", "預定買回期間", "買回期間")
    ds = re.findall(r"\d{2,3}\s*[/.-]\s*\d{1,2}\s*[/.-]\s*\d{1,2}", period or "")
    sh = _shares(it, "預定買回之數量", "預定買回數量", "預定買回股數")
    return {
        "board_date": roc_date(re.sub(r"\s", "", _pick(it, "董事會決議日期", "決議日期") or "")),
        "purpose": (_pick(it, "買回股份目的", "買回目的") or "").rstrip("。") or None,
        "amount_cap": _num(_pick(it, "買回股份總金額上限", "總金額上限")),
        "period": [roc_date(re.sub(r"\s", "", x)) for x in ds[:2]] if ds else None,
        "planned_shares": sh,
        "price_low": lo, "price_high": hi,
        "method": (_pick(it, "買回方式") or "").rstrip("。") or None,
        "bought_shares": _shares(it, "本次已買回股份數量", "已買回股份數量", "實際買回股數", "實際買回數量"),
        "bought_amount": _num(_pick(it, "本次已買回股份總金額", "已買回股份總金額")),
        # 2026-12-01 實際公告:「預定買回股份占…比率」(決議)與「累積已持有…占…比率」(執行完畢)要分開
        "planned_pct_filed": _num(_pick(it, "預定買回股份占公司已發行股份總數之比率")),
        "held_pct_issued": _num(_pick(it, "累積已持有自己公司股份數量占公司已發行股份總數之比率", exclude=("預定",))),
        "avg_price": _num(_pick(it, "平均每股買回價格", "平均買回價格")),
        "unfinished_reason": _pick(it, "未執行完畢之原因", "未執行完畢原因"),
        "n_items": len(it),
    }


def parse_rows(rows, market):
    if not rows:
        return []
    keys = list(rows[0].keys())
    kc = _field(keys, "公司代號", "securitiescompanycode", "companycode")
    kn = _field(keys, "公司名稱", "companyname", "companyabbreviation")
    ks = _field(keys, "主旨", "subject", "title")
    kd = _field(keys, "發言日期", "spokesmandate", "date")
    kt = _field(keys, "發言時間", "spokesmantime", "time")
    kf = _field(keys, "事實發生日", "factdate")
    kb = _field(keys, "說明", "description", "content")
    out = []
    for r in rows:
        code = str(r.get(kc) or "").strip()
        title = str(r.get(ks) or "").strip()
        if not re.fullmatch(r"\d{4}", code) or not TITLE_RE.search(title):
            continue
        out.append({"date": roc_date(r.get(kd)), "time": str(r.get(kt) or "").strip(), "code": code,
                    "name": str(r.get(kn) or "").strip(), "market": market, "title": title,
                    "fact_date": roc_date(r.get(kf)), "body": str(r.get(kb) or "")})
    return out


# ------------------------------------------------------------------ 判讀數字
def _rows(p):
    if not os.path.exists(p):
        return []
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_context(base="."):
    ctx = {"issued": {}, "pb": {}, "bs": {}, "pledge": {}, "px": {}, "taiex": []}
    for r in _rows(os.path.join(base, "af_data", "company.csv.gz")):
        ctx["issued"][r["code"]] = float(r["issued_shares"] or 0) or None
    for f in ("per.csv.gz", "per_daily.csv.gz"):
        for r in _rows(os.path.join(base, "af_data", f)):
            try:
                v = float(r["pbr"])
            except (TypeError, ValueError):
                continue
            if v > 0:
                ctx["pb"].setdefault(r["code"], {})[r["date"]] = v
    for r in _rows(os.path.join(base, "af_data", "bs.csv.gz")):
        try:
            ctx["bs"].setdefault(r["code"], {}).setdefault(r["date"], {})[r["type"]] = float(r["value"])
        except (TypeError, ValueError):
            pass
    for r in _rows(os.path.join(base, "af_data", "insider_monthly.csv.gz")):
        try:
            sh, pl = float(r["dir_shares"]), float(r["dir_pledged"])
        except (TypeError, ValueError):
            continue
        if sh > 0:
            ctx["pledge"].setdefault(r["code"], {})[r["ym"]] = round(pl / sh * 100, 2)
    for p in sorted(glob.glob(os.path.join(base, "price_history", "2*.json"))):
        d = os.path.basename(p)[:8]
        try:
            snap = json.load(open(p, encoding="utf-8"))
        except ValueError:
            continue
        for c, v in snap.items():
            if v and v[0]:
                ctx["px"].setdefault(c, []).append((d, v[0]))
    tx = (json.load(open(os.path.join(base, "theme_page", "cache", "_TAIEX.json"), encoding="utf-8")).get("px")
          if os.path.exists(os.path.join(base, "theme_page", "cache", "_TAIEX.json")) else []) or []
    ctx["taiex"] = [(d, v) for d, v in tx if v]
    return ctx


def cross_sets(base="."):
    """公告當下的交叉名單:發酵雷達 A 區多源共振(daily_digest.json)、錯殺回檔(daily.json disloc)"""
    def ld(f):
        try:
            return json.load(open(os.path.join(base, f), encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    a = {str(r.get("code")) for r in ld("daily_digest.json").get("A_multi_source_resonance") or []}
    d = {str(x.get("stock_id")) for x in ((ld("daily.json").get("disloc") or {}).get("items") or [])}
    return [("多源共振", a), ("錯殺回檔", d)]


def market_state(ctx):
    tx = ctx["taiex"][-250:]
    if not tx:
        return None
    hi = max(v for _, v in tx)
    cur = tx[-1][1]
    return {"asof": tx[-1][0], "close": cur, "high_1y": hi, "from_high_pct": round((cur / hi - 1) * 100, 1)}


def enrich(ev, ctx):
    c, p = ev["code"], ev.get("parsed") or {}
    e = {}
    iss = ctx["issued"].get(c)
    if p.get("planned_pct_filed") is not None:          # 2026-12-01:優先用公司公告的比率
        e["planned_pct_issued"] = p["planned_pct_filed"]
    elif iss and p.get("planned_shares"):
        e["planned_pct_issued"] = round(p["planned_shares"] / iss * 100, 2)
    if p.get("planned_shares") and p.get("price_high"):
        e["planned_cost_max"] = round(p["planned_shares"] * p["price_high"])
    px = ctx["px"].get(c) or []
    if px:
        d0, cur = px[-1]
        hi = max(v for _, v in px)
        e.update({"close": cur, "close_date": d0, "recent_high": hi, "recent_days": len(px),
                  "from_recent_high_pct": round((cur / hi - 1) * 100, 1)})
        if p.get("price_high"):
            e["close_vs_price_high_pct"] = round((cur / p["price_high"] - 1) * 100, 1)
        if p.get("price_low") and p.get("price_high") and p["price_high"] > p["price_low"]:
            e["pos_in_range"] = round((cur - p["price_low"]) / (p["price_high"] - p["price_low"]), 2)
    pb = ctx["pb"].get(c) or {}
    if pb:
        ds = sorted(pb)
        cur = pb[ds[-1]]
        vals = [pb[d] for d in ds]
        e.update({"pb": cur, "pb_date": ds[-1], "pb_since": ds[0],
                  "pb_pctile": round(sum(v < cur for v in vals) / len(vals) * 100, 0) if len(vals) >= 250 else None})
    bs = ctx["bs"].get(c) or {}
    if bs:
        q = max(bs)
        b = bs[q]
        if "CashAndCashEquivalents" in b:
            debt = sum(b.get(k, 0) for k in ("ShorttermBorrowings", "LongtermBorrowings", "LongtermLiabilitiesCurrentPortion"))
            net = b["CashAndCashEquivalents"] - debt
            e.update({"bs_quarter": q, "net_cash": net})
            # 2026-12-01:「買回股份總金額上限」是法定上限(大東電 34.7 億 vs 董事會實際 3.6 億)→ 改用預定股數 × 區間上限
            if e.get("planned_cost_max"):
                e["net_cash_vs_cost"] = round(net / e["planned_cost_max"], 2)
    pl = ctx["pledge"].get(c) or {}
    if pl:
        ym = max(pl)
        e.update({"pledge_pct": pl[ym], "pledge_ym": ym, "pledge_high": pl[ym] > PLEDGE_HIGH})
    return e


# ------------------------------------------------------------------ 主程式
FETCH_TRIES = 3
FETCH_WAITS = (5, 15)            # 第 1、2 次失敗後各等幾秒
FETCH_TIMEOUT = (10, 60)         # (連線, 讀取)


def _retryable(e):
    """連線錯誤 / 逾時 / JSON 解碼錯誤 → 重試;其他(例如解析程式錯誤)不重試"""
    return isinstance(e, (requests.exceptions.ConnectionError, requests.exceptions.Timeout, ValueError))


def _last_ok(prev, mk):
    """前一份 buyback_signals.json 的上次成功時間:成功的那次用 last_ok(舊檔沒有就用 generated_at),失敗的那次沿用 stale_from"""
    st = ((prev or {}).get("sources") or {}).get(mk) or {}
    if st.get("ok"):
        return st.get("last_ok") or (prev or {}).get("generated_at")
    return st.get("stale_from")


def fetch(get=None, sleep=time.sleep, prev=None, now=None):
    """2026-12-28:每個來源最多 3 次(間隔 5s、15s),timeout=(10,60);status 加 attempts,全失敗時加 stale_from"""
    s = requests.Session()
    s.headers.update(UA)
    now_s = (now or dt.datetime.now(TPE)).isoformat(timespec="seconds")
    rows, status = [], {}
    for mk, url in SOURCES:
        err, attempts = None, 0
        for attempts in range(1, FETCH_TRIES + 1):
            try:
                j = get(url) if get else s.get(url, timeout=FETCH_TIMEOUT).json()
                got = parse_rows(j if isinstance(j, list) else [], mk)
                rows += got
                status[mk] = {"ok": True, "n_all": len(j) if isinstance(j, list) else 0, "n_buyback": len(got),
                              "attempts": attempts, "last_ok": now_s}
                err = None
                break
            except Exception as e:      # noqa: BLE001
                err = e
                if not _retryable(e) or attempts == FETCH_TRIES:
                    break
                sleep(FETCH_WAITS[attempts - 1])
        if err is not None:
            status[mk] = {"ok": False, "err": str(err)[:200], "attempts": attempts, "stale_from": _last_ok(prev, mk)}
        sleep(3)
    return rows, status


def run(base=".", now=None, get=None, sleep=time.sleep):
    now = now or dt.datetime.now(TPE)
    evp = os.path.join(base, EV_FILE)
    events = json.load(open(evp, encoding="utf-8")) if os.path.exists(evp) else []
    seen = {(e["date"], e["code"], e["title"]) for e in events}
    try:
        prev = json.load(open(os.path.join(base, OUT), encoding="utf-8"))
    except (OSError, ValueError):
        prev = None
    rows, status = fetch(get, sleep, prev, now)
    ctx = load_context(base)
    xs = cross_sets(base)
    new = 0
    for r in rows:
        k = (r["date"], r["code"], r["title"])
        if k in seen:
            continue
        seen.add(k)
        r["parsed"] = parse_body(r["body"])
        r["type"] = classify_body(r["title"], r["parsed"])
        r["first_seen"] = now.isoformat(timespec="seconds")
        events.append(r)
        new += 1
    # 2026-12-01:解析規則修正後,舊事件也依原始說明重新解析(公告內容本身不變;metrics_at_seen 不重算)
    for e in events:
        e["parsed"] = parse_body(e.get("body"))
        e["type"] = classify_body(e.get("title"), e["parsed"])
    # 2026-11-30 bbeval:公告當下的數字第一次看到就凍結(事後表現追蹤的分組用,之後不改寫;見 docs/prereg_buyback_signals.md)
    for e in events:
        if "metrics_at_seen" not in e:
            e["metrics_at_seen"] = enrich(e, ctx)
            e["cross_at_seen"] = [t for t, st in xs if e["code"] in st]
            if e.get("first_seen", "")[:10] != now.date().isoformat():
                e["frozen_late"] = now.date().isoformat()
    events.sort(key=lambda e: (e["date"] or "", e.get("time") or "", e["code"]))
    os.makedirs(os.path.dirname(evp), exist_ok=True)
    json.dump(events, open(evp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    cut = (now.date() - dt.timedelta(days=KEEP_DAYS)).isoformat()
    since = events[0]["date"] if events else None
    recent = []
    for e in events:
        if (e["date"] or "") < cut:
            continue
        x = {k: e[k] for k in ("date", "time", "code", "name", "market", "title", "type", "fact_date")}
        x["parsed"] = e["parsed"]
        x["metrics"] = enrich(e, ctx)
        prior = [o for o in events if o["code"] == e["code"] and o["type"] == "resolution" and (o["date"] or "") < (e["date"] or "")]
        x["prior_resolutions"] = len(prior)
        if e["type"] == "completed":
            res = [o for o in events if o["code"] == e["code"] and o["type"] == "resolution"
                   and (o["date"] or "") <= (e["date"] or "")]
            plan = (res[-1]["parsed"] if res else None) or e["parsed"]
            if plan.get("planned_shares") and e["parsed"].get("bought_shares") is not None:
                x["execution_rate"] = round(min(1.0, e["parsed"]["bought_shares"] / plan["planned_shares"]), 3)
        recent.append(x)
    out = {"version": VERSION, "generated_at": now.isoformat(timespec="seconds"), "tracking_since": since,
           "sources": status, "new_today": new, "market": market_state(ctx),
           "notes": ["只描述公告內容與當下數字,不構成買賣建議",
                     "官方 OpenAPI 只提供最近一天的公告(實測隔天早上才換成前一天的);本系統從 tracking_since 起每天累積,「過往公告次數」只算累積期間",
                     "近期高點 = price_history 可得的近 2 個月收盤最高;PB 歷史自 af_data 可得最早日期起算,未滿 250 筆不給百分位",
                     f"董監設質 > {PLEDGE_HIGH:.0f}% 標「設質偏高」:買回可能兼有穩定股價、保護質押部位的動機"],
           "events": recent[::-1]}
    json.dump(out, open(os.path.join(base, OUT), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return out


if __name__ == "__main__":
    o = run()
    print(f"[bbsig] {VERSION} 新增 {o['new_today']} 筆、近 {KEEP_DAYS} 日 {len(o['events'])} 筆、來源 {o['sources']}")
    for e in o["events"][:10]:
        print(" ", e["date"], e["code"], e["name"], e["type"], e["title"][:40], json.dumps(e["parsed"], ensure_ascii=False)[:300])
    sys.exit(0)
