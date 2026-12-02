# -*- coding: utf-8 -*-
"""政府電子採購網決標資料 —— 來源探測(v2026-12-02-pccprobe)。只抓、印出欄位與樣本,不存任何檔案。
規則:先讀 robots.txt;同一主機間隔 ≥ 3 秒;誠實 User-Agent;403 / 429 / 驗證碼 → 記錄後跳過,不重試、不換路徑繞過。
候選:(1) 官方 web.pcc.gov.tw;(2) 政府資料開放平台 data.gov.tw 的決標資料集;(3) g0v 社群整理的 pcc.g0v.ronny.tw API(非官方)。"""
import json
import re
import sys
import time
import urllib.robotparser as RP

import requests

UA = "quietfolio-research/1.0 (+https://github.com/thomaschko/quietfolio-data)"
H = {"User-Agent": UA}
_last, _robots = {}, {}


def host_of(url):
    return re.match(r"https?://[^/]+", url).group(0)


def robots_ok(url):
    h = host_of(url)
    if h not in _robots:
        rp = RP.RobotFileParser()
        try:
            r = requests.get(h + "/robots.txt", headers=H, timeout=20)
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            _robots[h] = (rp, r.status_code, r.text[:600] if r.status_code == 200 else None)
        except Exception as e:      # noqa: BLE001
            _robots[h] = (None, type(e).__name__, None)
        print(json.dumps({"robots": h, "status": _robots[h][1], "text": _robots[h][2]}, ensure_ascii=False), flush=True)
    rp = _robots[h][0]
    return True if rp is None else rp.can_fetch(UA, url)


def get(url, **kw):
    h = host_of(url)
    t = time.time() - _last.get(h, 0)
    if t < 3:
        time.sleep(3 - t)
    _last[h] = time.time()
    try:
        return requests.get(url, headers=H, timeout=40, **kw)
    except Exception as e:      # noqa: BLE001
        return e


def rec(name, url, **info):
    print(json.dumps({"name": name, "url": url, **info}, ensure_ascii=False)[:3000], flush=True)


def probe(name, url, params=None, show_json=True):
    if not robots_ok(url):
        rec(name, url, status="robots_disallow")
        return None
    r = get(url, params=params)
    if isinstance(r, Exception):
        rec(name, url, status="error", err=type(r).__name__)
        return None
    t = r.text
    info = {"status": r.status_code, "bytes": len(r.content), "ctype": r.headers.get("content-type"),
            "captcha": bool(re.search(r"(?i)captcha|驗證碼|recaptcha", t[:30000]))}
    if r.status_code in (403, 429) or info["captcha"]:
        rec(name, r.url, **info, note="受限,跳過")
        return None
    if show_json:
        try:
            j = r.json()
            info["json_keys"] = list(j.keys())[:20] if isinstance(j, dict) else None
            info["sample"] = json.dumps(j, ensure_ascii=False)[:1500]
        except ValueError:
            info["head"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t))[:600]
    rec(name, r.url, **info)
    return r


def round2():
    """第二輪:官方 robots 再試一次;data.gov.tw 搜尋改 POST;g0v API 新網址 pcc-api.openfun.app"""
    r = get("https://web.pcc.gov.tw/robots.txt")
    rec("官方 robots 重試", "https://web.pcc.gov.tw/robots.txt", status=getattr(r, "status_code", type(r).__name__),
        text=(r.text[:800] if hasattr(r, "text") else None))
    for q in ("決標", "政府電子採購網"):
        url = "https://data.gov.tw/api/v2/rest/dataset"
        h = host_of(url)
        t = time.time() - _last.get(h, 0)
        if t < 3:
            time.sleep(3 - t)
        _last[h] = time.time()
        try:
            rr = requests.post(url, headers=H, json={"query": q, "size": 10, "page": 1}, timeout=40)
            try:
                j = rr.json()
                rec("data.gov.tw POST " + q, url, status=rr.status_code, sample=json.dumps(j, ensure_ascii=False)[:2000])
            except ValueError:
                rec("data.gov.tw POST " + q, url, status=rr.status_code, head=rr.text[:300])
        except Exception as e:      # noqa: BLE001
            rec("data.gov.tw POST " + q, url, status="error", err=type(e).__name__)
    base = "https://pcc-api.openfun.app"
    probe("g0v(新)標題查詢 資安", base + "/api/searchbytitle", params={"query": "資安", "page": 1})
    probe("g0v(新)廠商查詢 中華資安", base + "/api/searchbycompanyname", params={"query": "中華資安國際", "page": 1})
    probe("g0v(新)資料日期", base + "/api/getinfo")


if __name__ == "__main__":
    print("[pccprobe] v2026-12-02-pccprobe r2")
    round2()
    sys.exit(0)
    print("[pccprobe] v2026-12-02-pccprobe")
    # (1) 官方
    probe("官方首頁", "https://web.pcc.gov.tw/pis/", show_json=False)
    probe("官方決標查詢頁", "https://web.pcc.gov.tw/prkms/tender/common/advanced/indexTenderAdvanced", show_json=False)
    # (2) 政府資料開放平台
    for q in ("決標", "政府電子採購網"):
        probe("data.gov.tw " + q, "https://data.gov.tw/api/v2/rest/dataset", params={"q": q, "limit": 10})
    # (3) g0v 社群 API(非官方)
    probe("g0v 標題查詢 資安", "https://pcc.g0v.ronny.tw/api/searchbytitle", params={"query": "資安", "page": 1})
    probe("g0v 廠商查詢 中華資安", "https://pcc.g0v.ronny.tw/api/searchbycompanyname", params={"query": "中華資安國際", "page": 1})
    probe("g0v 資料日期", "https://pcc.g0v.ronny.tw/api/getinfo")
    sys.exit(0)
