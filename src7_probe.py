# -*- coding: utf-8 -*-
"""src7_probe.py — 發酵雷達 src7 投行公開觀點 來源探測(2026-11-28,一次性,只讀)
逐一檢查 robots.txt、HTTP 狀態、內容類型、列表結構(文章連結、標題、日期);把頁面快照印出前段,
並把原始 HTML / XML 存成 artifact(之後當測試 fixture)。"""
import os
import re
import sys
import time
from urllib import robotparser
from urllib.parse import urljoin, urlsplit

import requests

UA = "Mozilla/5.0 (compatible; quietfolio-research/1.0; read-only, low-frequency; +github.com/thomaschko/quietfolio-data)"
S = requests.Session()
S.headers.update({"User-Agent": UA, "Accept-Language": "en"})
OUT = "probe_out"
os.makedirs(OUT, exist_ok=True)
URLS = [
    ("db", "https://www.dbresearch.com/PROD/IE-PROD/RSS_GROUP_HOME_EN.calias"),
    ("ms", "https://www.morganstanley.com/insights"),
    ("hsbc", "https://www.business.hsbc.com/en-gb/products/global-investment-research"),
]


def robots(url):
    p = urlsplit(url)
    base = "%s://%s" % (p.scheme, p.netloc)
    try:
        r = S.get(base + "/robots.txt", timeout=20)
        print("  robots %s → HTTP %s" % (base, r.status_code))
        if r.status_code != 200:
            return True
        lines = [l for l in r.text.splitlines() if l.strip()]
        print("  robots 前 30 行:", " | ".join(lines[:30])[:1500])
        rp = robotparser.RobotFileParser()
        rp.parse(r.text.splitlines())
        ok = rp.can_fetch(UA, url) and rp.can_fetch("*", url)
        print("  can_fetch:", ok)
        return ok
    except requests.RequestException as e:
        print("  robots 例外", e)
        return True


def main():
    for key, url in URLS:
        print("\n=== %s %s ===" % (key, url))
        ok = robots(url)
        time.sleep(3)
        try:
            r = S.get(url, timeout=20)
        except requests.RequestException as e:
            print("  ✗", type(e).__name__, e)
            continue
        print("  HTTP %s %s %d bytes final=%s" % (r.status_code, r.headers.get("content-type"), len(r.content), r.url))
        open(os.path.join(OUT, key + (".xml" if key == "db" else ".html")), "wb").write(r.content)
        t = r.text
        if key == "db":
            items = re.findall(r"<item>(.*?)</item>", t, re.S)
            print("  RSS items:", len(items))
            for it in items[:6]:
                g = lambda tag: (re.search(r"<%s>(.*?)</%s>" % (tag, tag), it, re.S) or [None, None])[1]
                print("   -", (g("pubDate") or "")[:40], "|", (g("title") or "")[:100], "|", (g("link") or "")[:100])
                print("      desc:", re.sub(r"<[^>]+>|\s+", " ", g("description") or "")[:160])
        else:
            print("  title:", (re.search(r"<title>(.*?)</title>", t, re.S) or [None, ""])[1][:120])
            print("  含 __NEXT_DATA__:", "__NEXT_DATA__" in t, " 含 application/ld+json:", t.count("application/ld+json"),
                  " script 數:", t.count("<script"))
            links = []
            for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', t, re.S):
                href, txt = m.group(1), re.sub(r"<[^>]+>|\s+", " ", m.group(2)).strip()
                u = urljoin(r.url, href)
                if len(txt) > 25 and ("insight" in u or "research" in u or "articles" in u):
                    links.append((txt[:90], u[:140]))
            print("  可能的文章連結數:", len(links))
            for x in links[:12]:
                print("   -", x)
            dates = re.findall(r"\b(\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* 20\d\d|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{1,2}, 20\d\d|20\d\d-\d\d-\d\d)\b", t)
            print("  日期樣式:", len(dates), dates[:8])
            # View all 頁
            va = [urljoin(r.url, h) for h in re.findall(r'href="([^"]+)"[^>]*>\s*View all', t)]
            print("  View all 連結:", va[:5])
        time.sleep(3)


def round2():
    """第二輪:DB RSS 全文、DB 網站上的 RSS 連結;MS 文章卡片結構;HSBC insights 列表頁 __NEXT_DATA__ 結構"""
    import json
    print("\n=== DB RSS 全文 ===")
    r = S.get(URLS[0][1], timeout=20)
    print(r.text[:1400])
    time.sleep(3)
    for u in ("https://www.dbresearch.com/", "https://www.dbresearch.com/PROD/RI-PROD/RSS_GROUP_HOME_EN.calias"):
        try:
            r = S.get(u, timeout=20)
        except requests.RequestException as e:
            print("  ✗", u, e); continue
        print("  GET %s → %s %s %d" % (u, r.status_code, r.headers.get("content-type"), len(r.content)))
        rss = sorted(set(re.findall(r'href="([^"]*(?:rss|RSS)[^"]*)"', r.text)))
        print("   RSS 連結:", [urljoin(r.url, x) for x in rss][:15])
        if "<item>" in r.text:
            print("   items:", r.text.count("<item>"))
        time.sleep(3)
    print("\n=== MS 卡片結構 ===")
    r = S.get(URLS[1][1], timeout=20)
    t = r.text
    i = t.find("/insights/articles/")
    print(re.sub(r"\s+", " ", t[max(0, i - 1500):i + 900]))
    for m in list(re.finditer(r"November 2[34], 2026", t))[:2]:
        print("  日期附近:", re.sub(r"\s+", " ", t[max(0, m.start() - 700):m.start() + 120]))
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', t, re.S):
        print("  ld+json:", re.sub(r"\s+", " ", m.group(1))[:600])
    time.sleep(3)
    print("\n=== HSBC insights 列表 ===")
    r = S.get("https://www.business.hsbc.com/en-gb/insights", timeout=20)
    print("  HTTP", r.status_code, len(r.content))
    open(os.path.join(OUT, "hsbc_insights.html"), "wb").write(r.content)
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', r.text, re.S)
    if m:
        j = json.loads(m.group(1))
        s = json.dumps(j, ensure_ascii=False)
        print("  __NEXT_DATA__ 大小", len(s), "keys", list(j.get("props", {}).get("pageProps", {}).keys())[:20])
        hits = [(x.start()) for x in re.finditer(r'"(?:publishDate|publishedDate|date|articleDate)"', s)][:5]
        for h in hits:
            print("   ...", s[max(0, h - 400):h + 200])
    else:
        print("  無 __NEXT_DATA__;前 600 字:", r.text[:600])


def round3():
    """第三輪:DB RSS 目錄頁列出的各 feed,逐一看 item 數與最新日期"""
    r = S.get("https://www.dbresearch.com/PROD/IE-PROD/RSS_FEEDS_EN.calias", timeout=20)
    print("  RSS 目錄 HTTP", r.status_code, len(r.content))
    feeds = []
    for m in re.finditer(r'href="([^"]+\.calias[^"]*)"[^>]*>(.*?)</a>', r.text, re.S):
        u = urljoin(r.url, m.group(1).replace("&amp;", "&")); t = re.sub(r"<[^>]+>|\s+", " ", m.group(2)).strip()
        if "RSS" in u.upper() and u not in [f[0] for f in feeds]:
            feeds.append((u, t))
    print("  feed 數:", len(feeds))
    for u, t in feeds[:25]:
        time.sleep(3)
        try:
            x = S.get(u, timeout=20)
        except requests.RequestException as e:
            print("   ✗", u, e); continue
        items = re.findall(r"<item>(.*?)</item>", x.text, re.S)
        last = (re.search(r"<pubDate>(.*?)</pubDate>", items[0], re.S) or [None, None])[1] if items else None
        t0 = (re.search(r"<title>(.*?)</title>", items[0], re.S) or [None, None])[1] if items else None
        print("   %-50s items %2d 最新 %s | %s | %s" % (t[:50], len(items), last, (t0 or "")[:70], u[-60:]))


if __name__ == "__main__":
    round3()
    sys.exit(0)
