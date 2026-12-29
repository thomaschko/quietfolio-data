# -*- coding: utf-8 -*-
"""
sellside_insights.py — 發酵雷達 src7「國際投行公開觀點題材熱度」(v2026-11-28-src7)
============================================================
定位:確認訊號(加分),不是獨立觸發來源。只抓公開 Insights 列表的標題 / 網址 / 短摘要(≤ 200 字),
不登入、不繞過付費牆、不下載 PDF 全文。UI 標示「投行公開觀點(非完整研究報告)」。

來源(2026-11-28 探測,PR #110):
  db   Deutsche Bank Research RSS。規格指定的「New at DB Research」(RSS_GROUP_HOME_EN)目前 0 篇
       → 另讀同站 RSS 目錄裡唯一有內容的「Podzept - The Bigger Picture」(DB Research 研究團隊的節目,210 篇,有日期)。
       主 feed 恢復有內容時會自動一起讀。
  ms   Morgan Stanley Insights 列表頁(robots 允許)。卡片有標題與網址,但多數沒有日期
       → 日期用「第一次看到」;第一次執行(沒有歷史)抓到的舊卡片日期不明,不計入熱度,避免第一天假暴增。
  hsbc HSBC Business Insights 列表頁(規格的「View all」= /en-gb/insights;robots 允許)。
       頁面內嵌 __NEXT_DATA__ JSON,每篇有 title / date / url。
與規格不同處:檔案放在 repo 根目錄(沿用現有慣例,沒有 scripts/ data/ config/ 資料夾);
  多源共振的計分在 daily_digest.py(Python),GAS 只讀 daily_digest.json,所以不另寫 GAS 讀取程式。
穩定性:每個來源各自 try/except,失敗不影響其他來源,程式一律 exit 0;同一來源連續 3 天失敗 → stale。
"""
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import time
from urllib import robotparser
from urllib.parse import urljoin, urlsplit

VERSION = "v2026-11-28-src7"
OUT = "sellside_insights.json"
HIST = "sellside_insights_history.json"
KW_FILE = "sellside_theme_keywords.json"
UA = "Mozilla/5.0 (compatible; quietfolio-research/1.0; read-only, low-frequency; +github.com/thomaschko/quietfolio-data)"
TPE = dt.timezone(dt.timedelta(hours=8))
CFG = {"timeout": 20, "retries": 1, "gap": 3.0, "keep_days": 180, "window": 14, "baseline_days": 60,
       "surge_banks": 2, "surge_ratio": 2.0, "stale_fail_days": 3, "gemini_max": 20, "summary_max": 200}
BANK = {"db": "DB", "ms": "MS", "hsbc": "HSBC"}
SOURCES = {
    "db": ["https://www.dbresearch.com/PROD/IE-PROD/RSS_GROUP_HOME_EN.calias",
           "https://www.dbresearch.com/PROD/IE-PROD/RSS_PODCAST.calias"],
    "ms": ["https://www.morganstanley.com/insights"],
    "hsbc": ["https://www.business.hsbc.com/en-gb/insights"],
}


# ------------------------------------------------------------------ 共用
def clean(s, n=None):
    s = re.sub(r"<[^>]+>", " ", html.unescape(html.unescape(s or "")))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n] if n else s


def item_id(url):
    return hashlib.sha1(url.encode("utf-8")).hexdigest()


def parse_date(s):
    """RFC 822(RSS)/ ISO / 'November 24, 2026' / '17 November 2026' → 'YYYY-MM-DD';不認得 → None"""
    s = (s or "").strip()
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%B %d, %Y", "%d %B %Y", "%b %d, %Y", "%d %b %Y"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    return "%s-%s-%s" % m.groups() if m else None


class Fetcher:
    def __init__(self, session=None, sleep=time.sleep):
        import requests
        self.s = session or requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "en"})
        self.sleep, self.robots, self.last = sleep, {}, {}

    def allowed(self, url):
        p = urlsplit(url)
        base = "%s://%s" % (p.scheme, p.netloc)
        if base not in self.robots:
            rp = None
            try:
                r = self.s.get(base + "/robots.txt", timeout=CFG["timeout"])
                if r.status_code == 200:
                    rp = robotparser.RobotFileParser()
                    rp.parse(r.text.splitlines())
            except Exception:                    # noqa: BLE001
                rp = None
            self.robots[base] = rp
        rp = self.robots[base]
        return rp is None or (rp.can_fetch(UA, url) and rp.can_fetch("*", url))

    def get(self, url):
        if not self.allowed(url):
            raise RuntimeError("robots.txt 不允許 %s" % url)
        host = urlsplit(url).netloc
        w = CFG["gap"] - (time.time() - self.last.get(host, 0))
        if w > 0:
            self.sleep(w)
        err = None
        for attempt in range(CFG["retries"] + 1):
            try:
                r = self.s.get(url, timeout=CFG["timeout"])
                self.last[host] = time.time()
                if r.status_code == 200:
                    return r.text
                err = "HTTP %s" % r.status_code
                if r.status_code in (401, 403, 429):         # 被擋 / 要登入 → 不重試、不繞過
                    break
            except Exception as e:                           # noqa: BLE001
                err = type(e).__name__
            if attempt < CFG["retries"]:
                self.sleep(5)
        raise RuntimeError("%s %s" % (err, url))


# ------------------------------------------------------------------ 解析(純函式,附 fixture 測試)
def parse_db_rss(xml):
    out = []
    for it in re.findall(r"<item>(.*?)</item>", xml or "", re.S):
        g = lambda tag: (re.search(r"<%s[^>]*>(.*?)</%s>" % (tag, tag), it, re.S) or [None, ""])[1]
        title, link = clean(re.sub(r"<!\[CDATA\[|\]\]>", "", g("title"))), clean(g("link"))
        if not title or not link:
            continue
        desc = clean(re.sub(r"<!\[CDATA\[|\]\]>", "", g("description")))
        out.append({"source": "db", "title": title, "url": link, "date": parse_date(clean(g("pubDate"))),
                    "summary": desc[:CFG["summary_max"]], "_text": desc})
    return out


def parse_ms(page, base="https://www.morganstanley.com/insights"):
    """卡片 <a class="card-block__card" … aria-label="標題" href="/insights/…">;同一網址只留一次。
    卡片內若有 eyebrow 日期(Podcast)就用,否則 date=None(由呼叫端用第一次看到的日期)"""
    # 2026-12-28:12/16 起 MS 改版(href 移到 class 前面、class 多一個值)→ 舊的「<a class="card-block__card"」寫死順序抓不到。
    #   改成抓所有 <a>,class 屬性裡有 card-block__card 才算;href / aria-label 各自找;沒有 aria-label 用 card-block__title 文字
    out, seen = [], set()
    for m in re.finditer(r'<a\b([^>]*)>(.*?)</a>', page or "", re.S | re.I):
        attrs, body = m.group(1), m.group(2)
        cls = re.search(r'\bclass\s*=\s*["\']([^"\']*)["\']', attrs)
        if not cls or "card-block__card" not in cls.group(1).split():
            continue
        href = re.search(r'\bhref\s*=\s*["\']([^"\']+)["\']', attrs)
        title = re.search(r'\baria-label\s*=\s*"([^"]+)"', attrs) or re.search(r"\baria-label\s*=\s*'([^']+)'", attrs)
        if not title:
            title = re.search(r'class="[^"]*\bcard-block__title\b[^"]*"[^>]*>(.*?)</(?:h\d|div|p|span)>', body, re.S)
        if not href or not title or not clean(title.group(1)):
            continue
        url = urljoin(base, html.unescape(href.group(1)))
        if "/insights/" not in url or url in seen:
            continue
        seen.add(url)
        desc = re.search(r'class="[^"]*card-block__(?:description|body|text)[^"]*"[^>]*>(.*?)</', body, re.S)
        eyebrow = re.search(r'class="[^"]*card-block__(?:eyebrow|subtitle)[^"]*"[^>]*>(.*?)</', body, re.S)
        eb = clean(eyebrow.group(1)) if eyebrow else ""
        cat = eb if eb and not parse_date(eb) else None
        out.append({"source": "ms", "title": clean(title.group(1)), "url": url, "date": parse_date(eb) if eb else None,
                    "summary": clean(desc.group(1), CFG["summary_max"]) if desc else "", "category": cat,
                    "_text": " ".join(x for x in (clean(desc.group(1)) if desc else "", cat or "") if x)})
    return out


def _walk(o):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def _val(x):
    return x.get("value") if isinstance(x, dict) else x


def parse_hsbc(page, base="https://www.business.hsbc.com"):
    """__NEXT_DATA__ 裡所有 {title:{value}, date:{value}, …連結…} 的物件;網址取物件內第一個 /insights/ 連結"""
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', page or "", re.S)
    if not m:
        raise ValueError("HSBC:找不到 __NEXT_DATA__(頁面結構可能改版)")
    data = json.loads(m.group(1))
    out, seen = [], set()
    for o in _walk(data):
        t, d = _val(o.get("title")), _val(o.get("date"))
        if not isinstance(t, str) or not isinstance(d, str) or not re.match(r"\d{4}-\d{2}-\d{2}", d):
            continue
        href = None
        for x in _walk({k: v for k, v in o.items() if k not in ("title", "date", "image")}):
            for k in ("href", "url"):
                v = x.get(k)
                if isinstance(v, str) and "/insights/" in v:
                    href = v
                    break
            if href:
                break
        if not href:
            continue
        url = urljoin(base, href)
        if url in seen:
            continue
        seen.add(url)
        summ = ""
        for k in ("standfirst", "lead", "description", "summary", "teaser"):
            v = _val(o.get(k))
            if isinstance(v, str) and v.strip():
                summ = v
                break
        theme = _val(o.get("themeName"))
        out.append({"source": "hsbc", "title": clean(t), "url": url, "date": d[:10],
                    "summary": clean(summ, CFG["summary_max"]), "category": clean(theme) if isinstance(theme, str) else None,
                    "_text": clean(summ)})
    return out


# ------------------------------------------------------------------ 題材比對
def load_rules(path=KW_FILE):
    with open(path, encoding="utf-8") as f:
        j = json.load(f)
    rules = [(re.compile(r["pattern"], re.I), r["theme"]) for r in j["rules"]]
    return rules, re.compile(j.get("ai_hint") or r"\bAI\b", re.I), [r["theme"] for r in j["rules"]]


def match_dict(text, rules):
    out = []
    for rx, th in rules:
        if rx.search(text or "") and th not in out:
            out.append(th)
    return out


def match_themes(items, rules, ai_hint, allowed, llm=None, max_calls=CFG["gemini_max"]):
    """字典優先;比不到且標題像 AI / 科技 → 問 Gemini(每次最多 max_calls 次,回答只收既有題材名);純總經 → []"""
    calls = 0
    for it in items:
        if it.get("themes") is not None and it.get("match"):
            continue
        text = "%s %s" % (it["title"], it.get("_text") or it.get("summary") or "")
        th = match_dict(text, rules)
        if th:
            it["themes"], it["match"] = th, "dict"
            continue
        it["themes"], it["match"] = [], "none"
        if llm is not None and calls < max_calls and ai_hint.search(text):
            calls += 1
            try:
                res, _ = llm.ask_json(
                    "你是題材分類器。只能從給定清單中挑選,沒有符合就回 none。只回 JSON:{\"themes\": [..]} 或 {\"themes\": \"none\"}。",
                    "清單:%s\n文章標題:%s\n摘要:%s" % ("、".join(allowed), it["title"], it.get("summary") or ""), only=("gemini",))
            except Exception:                    # noqa: BLE001
                res = None
            got = (res or {}).get("themes")
            if isinstance(got, list):
                got = [g for g in got if g in allowed]
                if got:
                    it["themes"], it["match"] = got, "gemini"
    return calls


# ------------------------------------------------------------------ 熱度
def theme_heat(hist_items, today, cfg=CFG):
    """近 14 天提及篇數、不同投行數;基準 = 再往前 60 天的篇數換算成每 14 天;
    surge = 投行數 ≥ 2 且 篇數 ≥ 2 × 基準(基準 0 時只看投行數 ≥ 2)。date=None(日期不明)不計。"""
    w0 = (today - dt.timedelta(days=cfg["window"] - 1)).isoformat()
    b0 = (today - dt.timedelta(days=cfg["window"] + cfg["baseline_days"] - 1)).isoformat()
    agg = {}
    for it in hist_items:
        d = it.get("date")
        if not d or d > today.isoformat():
            continue
        for th in it.get("themes") or []:
            a = agg.setdefault(th, {"m": 0, "banks": set(), "base": 0, "items": []})
            if d >= w0:
                a["m"] += 1
                a["banks"].add(it["source"])
                a["items"].append(it)
            elif d >= b0:
                a["base"] += 1
    out = []
    for th, a in agg.items():
        if not a["m"]:
            continue
        base = round(a["base"] / (cfg["baseline_days"] / cfg["window"]), 2)
        nb = len(a["banks"])
        surge = nb >= cfg["surge_banks"] and (a["m"] >= cfg["surge_ratio"] * base if base > 0 else True)
        top = sorted(a["items"], key=lambda x: x.get("date") or "", reverse=True)[:3]
        out.append({"theme": th, "mentions_14d": a["m"], "banks_14d": nb, "banks": sorted(BANK[b] for b in a["banks"]),
                    "baseline_60d_per14d": base, "surge": surge,
                    "examples": [{"source": BANK[x["source"]], "date": x.get("date"), "title": x["title"], "url": x["url"]} for x in top]})
    out.sort(key=lambda x: (not x["surge"], -x["banks_14d"], -x["mentions_14d"]))
    return out


# ------------------------------------------------------------------ 主流程
PARSERS = {"db": parse_db_rss, "ms": parse_ms, "hsbc": parse_hsbc}


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


ZERO_DUMP = os.path.join("fixtures", "src7", "_last_%s_zero.html")


def zero_hit_note(page):
    page = page or ""
    t = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    return "0 筆:頁面 %d bytes,<title>%s" % (len(page.encode("utf-8")), clean(t.group(1))[:60] if t else "(無)")


def dump_zero_page(base, src, page):
    p = os.path.join(base, ZERO_DUMP % src)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write((page or "")[:3000])
    except OSError:
        pass


def run(fetcher=None, now=None, llm=None, base=".", urls=None):
    now = now or dt.datetime.now(TPE)
    today = now.date()
    j = lambda p: os.path.join(base, p)
    f = fetcher or Fetcher()
    hist = load_json(j(HIST), {"items": [], "source_state": {}})
    old = {it["id"]: it for it in hist.get("items", [])}
    state = hist.get("source_state", {})
    rules, ai_hint, allowed = load_rules(j(KW_FILE))
    sources, fresh = {}, []
    for src, us in (urls or SOURCES).items():
        st = state.setdefault(src, {"last_ok": None, "fail_dates": []})
        got, errs = [], []
        for u in us:
            try:
                page = f.get(u)
                res = PARSERS[src](page)
                if not res:                              # 200 但 0 筆 → 多半是改版:記頁面大小 / title,存前 3000 字方便比對
                    errs.append(zero_hit_note(page))
                    dump_zero_page(base, src, page)
                got += res
            except Exception as e:                       # noqa: BLE001
                errs.append(str(e)[:160])
        first_time = not any(o["source"] == src for o in old.values())
        for it in got:
            it["id"] = item_id(it["url"])
            prev = old.get(it["id"])
            it["first_seen"] = (prev or {}).get("first_seen") or today.isoformat()
            if not it.get("date"):
                # 列表沒有日期:用第一次看到的日期;第一次執行時已在列表上的舊文章日期不明 → 不計熱度
                it["date"] = (prev or {}).get("date") if prev else (None if first_time else today.isoformat())
                it["date_estimated"] = True
            if prev:
                it["themes"], it["match"] = prev.get("themes"), prev.get("match")
        ok = bool(got) and (not errs or len(errs) < len(us))
        if ok:
            st["last_ok"] = now.isoformat(timespec="seconds")
            st["fail_dates"] = []
        elif today.isoformat() not in st["fail_dates"]:
            st["fail_dates"] = (st["fail_dates"] + [today.isoformat()])[-10:]
        status = "ok" if ok else ("stale" if len(st["fail_dates"]) >= CFG["stale_fail_days"] else "fail")
        sources[src] = {"status": status, "items": len(got), "last_ok": st["last_ok"], "errors": errs or None}
        fresh += got
        print("[src7] %s %s:%d 筆%s" % (src, status, len(got), (" 錯誤:" + "; ".join(errs)) if errs else ""))
    calls = match_themes([it for it in fresh if not it.get("match")], rules, ai_hint, allowed, llm)
    merged = dict(old)
    for it in fresh:
        it.pop("_text", None)
        merged[it["id"]] = it
    cut = (today - dt.timedelta(days=CFG["keep_days"])).isoformat()
    items = sorted([it for it in merged.values() if (it.get("date") or it.get("first_seen") or "") >= cut],
                   key=lambda x: (x.get("date") or x.get("first_seen") or ""), reverse=True)
    heat = theme_heat(items, today)
    out = {"version": VERSION, "generated_at": now.isoformat(timespec="seconds"), "sources": sources,
           "label": "投行公開觀點(非完整研究報告)", "gemini_calls": calls,
           "items": [it for it in items if (it.get("date") or it.get("first_seen")) >= (today - dt.timedelta(days=30)).isoformat()],
           "theme_heat": heat}
    with open(j(OUT), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    with open(j(HIST), "w", encoding="utf-8") as fh:
        json.dump({"version": VERSION, "items": items, "source_state": state}, fh, ensure_ascii=False, indent=1)
    print("[src7] %s 合計 %d 篇(歷史 %d)、Gemini %d 次、熱度題材 %d、surge %s" % (
        VERSION, len(fresh), len(items), calls, len(heat), [h["theme"] for h in heat if h["surge"]]))
    return out


def main():
    llm = None
    try:
        import llm_client
        c = llm_client.LLMChain()
        llm = c if c.available else None
    except Exception:                                    # noqa: BLE001
        llm = None
    try:
        run(llm=llm)
    except Exception as e:                               # noqa: BLE001
        print("[src7] 整體失敗(不影響其他工作):%r" % e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
