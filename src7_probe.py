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


if __name__ == "__main__":
    main()
    sys.exit(0)
