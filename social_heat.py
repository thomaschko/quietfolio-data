# -*- coding: utf-8 -*-
"""社群討論熱度 v2026-12-03-social —— 動態題材第 3 階段(2026-12-03 使用者核准)。
來源(2026-12-03 探測確認可用;Reddit robots 不允許、Dcard 403 → 不做):
  Google Trends 每日熱門搜尋(台灣)RSS:trends.google.com/trending/rss?geo=TW(robots 只禁 /explore)
  PTT 股票版:最新 PTT_PAGES 頁的「標題」(不讀內文;網站 Content-Signal: search=yes, ai-train=no, use=reference → 只做參考統計)
  Hacker News:Algolia API 近 24 小時的 story 標題(國際科技話題)
規則:誠實 User-Agent、同一主機間隔 ≥ 3 秒、403 / 429 / 驗證頁 → 記錄後跳過,不重試、不繞過。
輸出 social_heat.json:今天各來源的標題(只存今天,覆寫);題材比對與基準由 theme_auto.py 做。只描述,不構成買賣建議。
"""
import datetime as dt
import html
import json
import os
import re
import sys
import time

import requests

VERSION = "v2026-12-03-social"
OUT = "social_heat.json"
UA = {"User-Agent": "quietfolio-research/1.0 (+https://github.com/thomaschko/quietfolio-data)"}
GAP = 3.0
PTT_PAGES = 5
TPE = dt.timezone(dt.timedelta(hours=8))
BLOCK_RE = re.compile(r"(?i)captcha|cf-challenge|just a moment|attention required")
_last = {}


def _get(url, params=None, get=None, sleep=time.sleep):
    h = re.match(r"https?://[^/]+", url).group(0)
    t = time.time() - _last.get(h, 0)
    if t < GAP:
        sleep(GAP - t)
    _last[h] = time.time()
    if get:
        return get(url, params)
    r = requests.get(url, params=params, headers=UA, timeout=30)
    if r.status_code in (401, 403, 429) or BLOCK_RE.search(r.text[:3000]):
        raise RuntimeError(f"受限 HTTP {r.status_code}")
    r.raise_for_status()
    return r


def google_trends(get=None, sleep=time.sleep):
    r = _get("https://trends.google.com/trending/rss", {"geo": "TW"}, get, sleep)
    txt = r.text if hasattr(r, "text") else str(r)
    items = []
    for blk in re.findall(r"<item>(.*?)</item>", txt, re.S):
        t = re.search(r"<title>(.*?)</title>", blk, re.S)
        news = re.findall(r"<ht:news_item_title>(.*?)</ht:news_item_title>", blk, re.S)
        if t:
            items.append({"q": html.unescape(t.group(1)).strip(), "news": [html.unescape(n).strip() for n in news][:3]})
    return items


def ptt_titles(get=None, sleep=time.sleep, pages=PTT_PAGES):
    url, out = "https://www.ptt.cc/bbs/Stock/index.html", []
    for _ in range(pages):
        r = _get(url, None, get, sleep)
        txt = r.text if hasattr(r, "text") else str(r)
        out += [html.unescape(t).strip() for t in re.findall(r'<div class="title">\s*<a[^>]*>([^<]+)</a>', txt)]
        prev = re.search(r'<a class="btn wide" href="(/bbs/Stock/index\d+\.html)">[^<]*上頁', txt)
        if not prev:
            break
        url = "https://www.ptt.cc" + prev.group(1)
    return [t for t in out if not t.startswith("[公告]")]


def hn_titles(now, get=None, sleep=time.sleep):
    since = int((now - dt.timedelta(hours=24)).timestamp())
    r = _get("https://hn.algolia.com/api/v1/search_by_date",
             {"tags": "story", "numericFilters": f"created_at_i>{since}", "hitsPerPage": 1000}, get, sleep)
    j = r.json() if hasattr(r, "json") else r
    return [h.get("title") for h in j.get("hits") or [] if h.get("title")]


def run(base=".", now=None, get=None, sleep=time.sleep):
    now = now or dt.datetime.now(TPE)
    print(f"[social] {VERSION}")
    out = {"version": VERSION, "generated_at": now.isoformat(timespec="seconds"), "sources": {}, "gt": [], "ptt": [], "hn": []}
    for key, fn in (("gt", lambda: google_trends(get, sleep)), ("ptt", lambda: ptt_titles(get, sleep)),
                    ("hn", lambda: hn_titles(now, get, sleep))):
        try:
            out[key] = fn()
            out["sources"][key] = {"ok": True, "n": len(out[key])}
        except Exception as e:      # noqa: BLE001
            out["sources"][key] = {"ok": False, "err": str(e)[:120]}
    out["notes"] = ["只存今天的標題(PTT 只讀標題、不讀內文);題材比對與基準在 theme_auto.py",
                    "Reddit(robots 不允許)、Dcard(403)不做;只描述,不構成買賣建議"]
    with open(os.path.join(base, OUT), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[social] {out['sources']}")
    return out


if __name__ == "__main__":
    o = run()
    print("  Google Trends:", [x["q"] for x in o["gt"][:20]])
    print("  PTT:", o["ptt"][:15])
    print("  HN:", o["hn"][:10])
    sys.exit(0)
