# -*- coding: utf-8 -*-
"""庫藏股紀律濾網 — 資料來源探測(v2026-11-30-bbprobe)。只抓、印出欄位與樣本,不存任何檔案。
規則:先讀 robots.txt;同一主機間隔 ≥ 3 秒;誠實 User-Agent;403 / 429 / 驗證碼 → 記錄後跳過,不重試、不換來源。"""
import json
import re
import sys
import time
import urllib.robotparser as RP

import requests

UA = "quietfolio-research/1.0 (+https://github.com/thomaschko/quietfolio-data)"
H = {"User-Agent": UA}
_last = {}
_robots = {}
OUT = []


def wait(host):
    t = time.time() - _last.get(host, 0)
    if t < 3:
        time.sleep(3 - t)
    _last[host] = time.time()


def robots_ok(url):
    host = re.match(r"https?://[^/]+", url).group(0)
    if host not in _robots:
        rp = RP.RobotFileParser()
        try:
            r = requests.get(host + "/robots.txt", headers=H, timeout=20)
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            _robots[host] = (rp, r.status_code)
        except Exception as e:      # noqa: BLE001
            _robots[host] = (None, type(e).__name__)
    rp, _ = _robots[host]
    return True if rp is None else rp.can_fetch(UA, url)


def get(url, method="GET", **kw):
    host = re.match(r"https?://[^/]+", url).group(0)
    wait(host)
    try:
        return requests.request(method, url, headers=dict(H, **kw.pop("headers", {})), timeout=40, **kw)
    except Exception as e:      # noqa: BLE001
        return e


def record(name, url, **info):
    info = {"name": name, "url": url, **info}
    OUT.append(info)
    print(json.dumps(info, ensure_ascii=False)[:3000], flush=True)


def html_tables(t, max_rows=4):
    """很粗的 HTML 表格擷取:每個 <table> 的表頭與前幾列(只為了看欄位)"""
    out = []
    for tb in re.findall(r"<table.*?</table>", t, re.S | re.I)[:4]:
        rows = []
        for tr in re.findall(r"<tr.*?</tr>", tb, re.S | re.I)[:max_rows + 2]:
            cells = [re.sub(r"<[^>]+>|&nbsp;", " ", c).strip() for c in re.findall(r"<t[hd].*?</t[hd]>", tr, re.S | re.I)]
            cells = [re.sub(r"\s+", " ", c) for c in cells]
            if cells:
                rows.append(cells[:24])
        out.append(rows)
    return out


def mops_post(name, path, data):
    for host in ("https://mopsov.twse.com.tw", "https://mops.twse.com.tw"):
        url = host + "/mops/web/" + path
        if not robots_ok(url):
            record(name, url, status="robots_disallow")
            continue
        r = get(url, method="POST", data=data)
        if isinstance(r, Exception):
            record(name, url, status="error", err=type(r).__name__)
            continue
        t = r.text
        record(name, url, status=r.status_code, bytes=len(r.content),
               captcha=bool(re.search(r"(?i)captcha|驗證碼", t[:20000])), too_frequent="頻繁" in t[:5000],
               no_data=("查無" in t[:5000]) or ("無符合" in t[:5000]), tables=html_tables(t))
        if r.status_code == 200 and "<table" in t:
            return t
    return None


def section_buyback():
    base = {"encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1", "isQuery": "Y"}
    # 候選:庫藏股買回資訊彙總(依年度、市場別);年份以民國年
    for path in ("ajax_t35sc09", "ajax_t35sc08", "ajax_t35sc07"):
        for typek, yr in (("sii", "113"), ("otc", "113"), ("sii", "94")):
            mops_post(f"MOPS 庫藏股 {path} {typek} {yr}", path, dict(base, TYPEK=typek, year=yr, d1="", d2=""))
    # 個股查詢(驗收:3 家公司的原始公告)
    for co in ("2330", "2317", "1101"):
        mops_post(f"MOPS 庫藏股 個股 t35sc09 {co}", "ajax_t35sc09", dict(base, queryName="co_id", inpuType="co_id", TYPEK="all", co_id=co))


def section_pledge():
    base = {"encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1", "isQuery": "Y"}
    for path in ("ajax_stapap1", "ajax_t93sc01_1"):
        for yr, mo in (("110", "01"), ("100", "01")):
            mops_post(f"MOPS 董監持股設質 {path} 2330 {yr}/{mo}", path,
                      dict(base, queryName="co_id", inpuType="co_id", TYPEK="all", co_id="2330", year=yr, month=mo))


def section_capital_reduction():
    base = {"encodeURIComponent": "1", "step": "1", "firstin": "1", "off": "1", "isQuery": "Y"}
    for path in ("ajax_t35sc11", "ajax_t108sb19"):
        mops_post(f"MOPS 減資 / 註銷 {path} sii 113", path, dict(base, TYPEK="sii", year="113"))


def section_index_pb():
    try:
        import yfinance as yf
        df = yf.download("^TWII", start="2005-01-01", progress=False, auto_adjust=False)
        record("Yahoo ^TWII", "yfinance", rows=len(df), first=str(df.index[0].date()) if len(df) else None,
               last=str(df.index[-1].date()) if len(df) else None)
    except Exception as e:      # noqa: BLE001
        record("Yahoo ^TWII", "yfinance", status="error", err=str(e)[:200])
    for d in ("20060103", "20120103", "20200102"):
        url = f"https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?response=json&date={d}&selectType=ALL"
        if not robots_ok(url):
            record("TWSE BWIBBU_d " + d, url, status="robots_disallow")
            continue
        r = get(url)
        if isinstance(r, Exception):
            record("TWSE BWIBBU_d " + d, url, status="error", err=type(r).__name__)
            continue
        try:
            j = r.json()
            record("TWSE BWIBBU_d " + d, url, status=r.status_code, stat=j.get("stat"), date=j.get("date"),
                   fields=j.get("fields") or [t.get("fields") for t in j.get("tables", [])][:1], n=len(j.get("data") or []))
        except ValueError:
            record("TWSE BWIBBU_d " + d, url, status=r.status_code, err="not_json", head=r.text[:200])


def section_finmind():
    import os
    tok = os.environ.get("FINMIND_TOKEN", "").strip()
    url = "https://api.finmindtrade.com/api/v4/data"
    for ds in ("TaiwanStockTreasuryStock", "TaiwanStockCapitalReductionReferencePrice"):
        r = get(url, params={"dataset": ds, "data_id": "2330", "start_date": "2005-01-01"},
                headers={"Authorization": "Bearer " + tok} if tok else {})
        if isinstance(r, Exception):
            record("FinMind " + ds, url, status="error", err=type(r).__name__)
            continue
        try:
            j = r.json()
            rows = j.get("data") or []
            record("FinMind " + ds, url, status=r.status_code, msg=j.get("msg"), n=len(rows), keys=list(rows[0]) if rows else [],
                   first=rows[:1], last=rows[-1:])
        except ValueError:
            record("FinMind " + ds, url, status=r.status_code, err="not_json")


def section_round2():
    """第二輪:新版 MOPS 的 robots 與空殼頁內容;TWSE / TPEx OpenAPI 端點清單裡找庫藏股、設質、減資相關資料集"""
    r = get("https://mops.twse.com.tw/robots.txt")
    record("MOPS robots.txt", "https://mops.twse.com.tw/robots.txt", status=getattr(r, "status_code", type(r).__name__),
           text=(r.text[:1500] if hasattr(r, "text") else None))
    r = get("https://mops.twse.com.tw/mops/web/ajax_t35sc09", method="POST", data={"encodeURIComponent": "1", "step": "1", "TYPEK": "sii", "year": "113"})
    record("MOPS 舊 ajax 空殼頁內容", "https://mops.twse.com.tw/mops/web/ajax_t35sc09", body=(r.text[:947] if hasattr(r, "text") else None))
    kw = re.compile(r"庫藏|買回|設質|質押|減資|註銷")
    for name, url in (("TWSE OpenAPI", "https://openapi.twse.com.tw/v1/swagger.json"),
                      ("TPEx OpenAPI", "https://www.tpex.org.tw/openapi/swagger.json")):
        if not robots_ok(url):
            record(name + " swagger", url, status="robots_disallow")
            continue
        r = get(url)
        try:
            j = r.json()
        except Exception as e:      # noqa: BLE001
            record(name + " swagger", url, status=getattr(r, "status_code", None), err=str(e)[:100])
            continue
        hits = []
        for path, ops in (j.get("paths") or {}).items():
            for op in ops.values():
                txt = " ".join(str(op.get(k, "")) for k in ("summary", "description", "tags"))
                if kw.search(txt):
                    hits.append([path, op.get("summary")])
        record(name + " swagger 相關端點", url, n_paths=len(j.get("paths") or {}), hits=hits)
        for path, _ in hits[:6]:
            base = "https://openapi.twse.com.tw/v1" if "twse" in url else "https://www.tpex.org.tw/openapi"
            rr = get(base + path)
            try:
                rows = rr.json()
                record(name + " 樣本 " + path, base + path, status=rr.status_code, n=len(rows) if isinstance(rows, list) else None,
                       keys=list(rows[0].keys()) if isinstance(rows, list) and rows else None, first=rows[:2] if isinstance(rows, list) else None)
            except Exception as e:      # noqa: BLE001
                record(name + " 樣本 " + path, base + path, status=getattr(rr, "status_code", None), err=str(e)[:100])


def section_round3():
    """第三輪:政府資料開放平台(data.gov.tw)找庫藏股 / 設質資料集;MOPS 開放資料 t187ap04(重大訊息)是否含說明全文"""
    for q in ("庫藏股", "買回本公司股份", "設質"):
        url = "https://data.gov.tw/api/v2/rest/dataset"
        if not robots_ok(url):
            record("data.gov.tw " + q, url, status="robots_disallow")
            continue
        r = get(url, params={"q": q, "limit": 20})
        try:
            j = r.json()
            items = (j.get("result") or {}).get("data") if isinstance(j.get("result"), dict) else j.get("result")
            record("data.gov.tw " + q, url, status=r.status_code,
                   hits=[[x.get("identifier") or x.get("datasetId"), x.get("title"), x.get("publisher") or x.get("organization")]
                         for x in (items or [])][:20], raw_keys=list(j.keys()))
        except Exception as e:      # noqa: BLE001
            record("data.gov.tw " + q, url, status=getattr(r, "status_code", None), err=str(e)[:150],
                   head=(r.text[:300] if hasattr(r, "text") else None))
    url = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"
    r = get(url)
    try:
        rows = r.json()
        bb = [x for x in rows if "買回" in json.dumps(x, ensure_ascii=False)]
        record("TWSE 重大訊息 t187ap04_L 欄位", url, n=len(rows), keys=list(rows[0].keys()) if rows else None,
               buyback_sample=bb[:2])
    except Exception as e:      # noqa: BLE001
        record("TWSE 重大訊息 t187ap04_L", url, err=str(e)[:150])


if __name__ == "__main__":
    print("[bbprobe] v2026-11-30-bbprobe r3")
    for f in (section_round3,):
        try:
            f()
        except Exception as e:      # noqa: BLE001
            record(f.__name__, "-", status="crash", err=str(e)[:300])
    sys.exit(0)
