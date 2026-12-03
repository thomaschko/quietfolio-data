# -*- coding: utf-8 -*-
"""社群討論熱度來源探測(v2026-12-03-socialprobe)—— 動態題材第 3 階段候選。只抓、印出欄位與樣本,不存任何檔案。
規則:先讀 robots.txt;同一主機間隔 ≥ 3 秒;誠實 User-Agent;403 / 429 / 驗證碼 / Cloudflare 挑戰 → 記錄後跳過,不重試、不繞過。
候選:PTT 股票版、Hacker News(Algolia API)、Google Trends、Reddit、Dcard。"""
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
            ok = r.status_code == 200 and "<html" not in r.text[:300].lower()
            rp.parse(r.text.splitlines() if ok else [])
            _robots[h] = (rp, r.status_code, r.text[:500] if ok else None)
        except Exception as e:      # noqa: BLE001
            _robots[h] = (None, type(e).__name__, None)
        print(json.dumps({"robots": h, "status": _robots[h][1], "text": _robots[h][2],
                          "content_signal": re.findall(r"(?im)^content-signal:.*$", r.text) if ok else None}, ensure_ascii=False), flush=True)
    rp = _robots[h][0]
    return True if rp is None else rp.can_fetch(UA, url)


def probe(name, url, params=None, headers=None, parse=None):
    if not robots_ok(url):
        print(json.dumps({"name": name, "url": url, "status": "robots_disallow"}, ensure_ascii=False), flush=True)
        return
    h = host_of(url)
    t = time.time() - _last.get(h, 0)
    if t < 3:
        time.sleep(3 - t)
    _last[h] = time.time()
    try:
        r = requests.get(url, params=params, headers=dict(H, **(headers or {})), timeout=30)
    except Exception as e:      # noqa: BLE001
        print(json.dumps({"name": name, "url": url, "status": "error", "err": type(e).__name__}, ensure_ascii=False), flush=True)
        return
    txt = r.text
    info = {"name": name, "url": r.url, "status": r.status_code, "bytes": len(r.content), "ctype": r.headers.get("content-type"),
            "blocked": bool(re.search(r"(?i)captcha|cf-challenge|just a moment|attention required", txt[:3000])),   # 只看頁首(文章標題可能含「驗證碼」)
            "blocked_by": (re.search(r"(?i).{0,60}(captcha|驗證碼|cf-challenge|just a moment|attention required).{0,60}", txt[:20000]) or [None])[0]}
    if r.status_code in (401, 403, 429) or info["blocked"]:
        info["note"] = "受限,跳過"
    elif parse:
        try:
            info["sample"] = parse(r)
        except Exception as e:      # noqa: BLE001
            info["parse_err"] = str(e)[:120]
            info["head"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", txt))[:400]
    print(json.dumps(info, ensure_ascii=False)[:2500], flush=True)


if __name__ == "__main__":
    print("[socialprobe] v2026-12-03-socialprobe")
    probe("PTT 股票版", "https://www.ptt.cc/bbs/Stock/index.html",
          parse=lambda r: re.findall(r'<div class="title">\s*<a[^>]*>([^<]+)</a>', r.text)[:15])
    probe("Hacker News(Algolia)", "https://hn.algolia.com/api/v1/search_by_date", params={"query": "TSMC", "tags": "story", "hitsPerPage": 10},
          parse=lambda r: [[h.get("created_at"), h.get("title"), h.get("points")] for h in r.json().get("hits", [])][:10])
    probe("Google Trends(daily trends RSS)", "https://trends.google.com/trending/rss", params={"geo": "TW"},
          parse=lambda r: re.findall(r"<title>([^<]+)</title>", r.text)[:15])
    probe("Reddit r/semiconductors", "https://www.reddit.com/r/semiconductors/new.json", params={"limit": 10},
          parse=lambda r: [c["data"].get("title") for c in r.json()["data"]["children"]][:10])
    probe("Dcard 股票版", "https://www.dcard.tw/service/api/v2/forums/stock/posts", params={"limit": 10},
          parse=lambda r: [x.get("title") for x in r.json()][:10])
    sys.exit(0)
