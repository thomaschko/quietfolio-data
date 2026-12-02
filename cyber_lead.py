# -*- coding: utf-8 -*-
"""資安領先指標 cyberLeadSignals() v2026-12-02-cyber(規格 §6c)—— 每檔 0–100 的 lead_score,配分照規格、未經驗證。

1. 美系品牌領先:us_transcripts/cyber_lead.json(FTNT / PANW / CHKP 法說「product revenue / billings / firewall refresh / hardware」
   段落的平均情緒,本季 > 上季且 > 0 = 轉正)→ G14 資安硬體股(純度 A/B)+30;
   CRWD / PANW / FTNT「agentic / AI SOC / Charlotte / AgentiX / AI security」轉正 → 代理商(reseller)+10
2. 月營收加速度:近 3 月 YoY 平均 − 近 12 月 YoY 平均 > 10 個百分點 → +20(FinMind 月營收)
3. 合約負債(服務 / 軟體股):最近一季 YoY > 30% → +20;硬體股:存貨 YoY > 0 且 存貨 / 季營收 比一年前低 → +15(FinMind 資產負債表)
4. 標案:近 90 日以該公司為「得標廠商」、標題含資安詞的決標公告 → +15;得標金額合計 ≥ 近 12 個月營收 10% → 再 +10
   來源:g0v 社群整理的政府電子採購網 API(pcc-api.openfun.app,非官方;資料出處為行政院公共工程委員會政府電子採購網)。
   2026-12-02 探測:官方網站 robots.txt 連不上(不直接抓官方)、政府資料開放平台需 API 金鑰;g0v API 可查、聲明歡迎介接並註明出處。
5. 新專案 / 開案數 / design-win 新聞(G14 命中且同篇點名該公司,近 30 日)→ +10
6. 價先於量(只標記,不加分):20 日報酬 > 資安股中位數、今日量 > 20 日均量 1.5 倍、近 3 日新聞沒有點名
只描述,不構成買賣建議。
"""
import datetime as dt
import json
import os
import re
import statistics as st
import time

LEAD_HW_TICKERS = ("FTNT", "PANW", "CHKP")
LEAD_AI_TICKERS = ("CRWD", "PANW", "FTNT")
CACHE_DIR = os.path.join("theme_groups_history", "cyber_fin")
REV_REFRESH_DAYS = 5
BS_REFRESH_DAYS = 30
PCC_API = "https://pcc-api.openfun.app/api/searchbycompanyname"
PCC_CACHE = os.path.join("theme_groups_history", "cyber_pcc.json")
PCC_DAYS = 90
PCC_GAP = 3.0
PCC_UA = {"User-Agent": "quietfolio-research/1.0 (+https://github.com/thomaschko/quietfolio-data)"}
PCC_TITLE_RE = re.compile(r"資安|資通安全|網路安全|資訊安全|防火牆|弱點|滲透|零信任|SOC|入侵偵測|防毒|端點防護|社交工程|資安健診|個資")


def _load(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def is_hardware(s):
    return "G14_security_hw_platform" in (s.get("groups") or []) or s.get("security_hw_pct") is not None


# ------------------------------------------------------------------ FinMind(有快取)
def refresh_fin(codes, fm, today, base="."):
    """→ ({code: cache}, notes)。fm 為 theme_page_build.FinMind;None → 只讀快取"""
    out, notes = {}, []
    d = os.path.join(base, CACHE_DIR)
    os.makedirs(d, exist_ok=True)
    for c in codes:
        p = os.path.join(d, c + ".json")
        cache = _load(p, {"rev": [], "bs": {}, "meta": {}})
        meta = cache.setdefault("meta", {})
        if fm is not None:
            try:
                if not meta.get("rev_at") or (today - dt.date.fromisoformat(meta["rev_at"])).days >= REV_REFRESH_DAYS:
                    rows = fm.get("TaiwanStockMonthRevenue", c, (today - dt.timedelta(days=3 * 366)).isoformat())
                    if rows:
                        cache["rev"] = sorted({(int(r["revenue_year"]), int(r["revenue_month"])): float(r["revenue"])
                                               for r in rows if r.get("revenue") is not None}.items())
                        cache["rev"] = [[y, m, v] for (y, m), v in cache["rev"]]
                    meta["rev_at"] = today.isoformat()
                if not meta.get("bs_at") or (today - dt.date.fromisoformat(meta["bs_at"])).days >= BS_REFRESH_DAYS:
                    rows = fm.get("TaiwanStockBalanceSheet", c, (today - dt.timedelta(days=2 * 366)).isoformat())
                    if rows:
                        bs = {}
                        for r in rows:
                            if r.get("type") in ("Inventories", "CurrentContractLiabilities"):
                                try:
                                    bs.setdefault(r["date"], {})[r["type"]] = float(r["value"])
                                except (TypeError, ValueError):
                                    pass
                        cache["bs"] = bs
                    meta["bs_at"] = today.isoformat()
            except Exception as e:      # noqa: BLE001 —— 額度用完等:停止抓取,用快取
                notes.append(f"FinMind 停止:{str(e)[:80]}")
                fm = None
            with open(p, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False, separators=(",", ":"))
        out[c] = cache
    return out, notes


def rev_accel(rev):
    """近 3 月 YoY 平均 − 近 12 月 YoY 平均(百分點);月資料不足 24 個月 → None"""
    m = {(y, mo): v for y, mo, v in rev}
    keys = sorted(m)
    yoy = []
    for (y, mo) in keys[-12:]:
        pv = m.get((y - 1, mo))
        if pv and pv > 0:
            yoy.append((m[(y, mo)] / pv - 1) * 100)
        else:
            return None
    if len(yoy) < 12:
        return None
    return round(st.mean(yoy[-3:]) - st.mean(yoy), 1)


def _quarter_rev(rev, qdate):
    """季末日 YYYY-MM-DD → 該季三個月營收合計"""
    y, mo = int(qdate[:4]), int(qdate[5:7])
    m = {(a, b): v for a, b, v in rev}
    vals = [m.get((y, mo - k)) for k in (0, 1, 2)]
    return sum(vals) if all(v is not None for v in vals) else None


def bs_signal(cache, hardware):
    bs = cache.get("bs") or {}
    ds = sorted(bs)
    if not ds:
        return None, None
    last = ds[-1]
    prev = f"{int(last[:4]) - 1}{last[4:]}"
    if prev not in bs:
        return None, None
    a, b = bs[last], bs[prev]
    if not hardware:
        x, y = a.get("CurrentContractLiabilities"), b.get("CurrentContractLiabilities")
        if x is None or not y:
            return None, None
        g = (x / y - 1) * 100
        return (20 if g > 30 else 0), f"合約負債 YoY {g:+.0f}%({last})"
    x, y = a.get("Inventories"), b.get("Inventories")
    qa, qb = _quarter_rev(cache.get("rev") or [], last), _quarter_rev(cache.get("rev") or [], prev)
    if x is None or not y or not qa or not qb:
        return None, None
    g = (x / y - 1) * 100
    ra, rb = x / qa, y / qb
    return (15 if g > 0 and ra < rb else 0), f"存貨 YoY {g:+.0f}%、存貨 / 季營收 {ra:.2f}(一年前 {rb:.2f})"


# ------------------------------------------------------------------ 標案(g0v 政府採購 API)
FULLNAME_CACHE = os.path.join("theme_groups_history", "cyber_fullnames.json")
FULLNAME_SOURCES = ("https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
                    "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O")


def _query_name(name):
    return re.sub(r"-KY.*$|\*", "", name)


def full_names(today, base=".", get=None):
    """官方公司全名(證交所 / 櫃買 OpenAPI 公司基本資料;每 30 天更新)→ {code: 全名去掉「股份有限公司」}
    2026-12-02:標案 API 用簡稱查,全名差很多的公司(華電網 = 華電聯網)會查不到 → 改用全名"""
    p = os.path.join(base, FULLNAME_CACHE)
    doc = _load(p, {})
    if doc.get("at") and (today - dt.date.fromisoformat(doc["at"])).days < 30 and doc.get("names"):
        return doc["names"]
    if get is None:
        import requests
        get = lambda u: requests.get(u, headers=PCC_UA, timeout=30, verify="tpex.org.tw" not in u).json()   # noqa: E731
    names = {}
    for u in FULLNAME_SOURCES:
        try:
            for r in get(u) or []:
                c = str(r.get("公司代號") or r.get("SecuritiesCompanyCode") or r.get("CompanyCode") or "").strip()
                n = str(r.get("公司名稱") or r.get("CompanyName") or "").strip()
                if c and n:
                    names[c] = re.sub(r"股份有限公司$|\s+", "", n)
        except Exception:      # noqa: BLE001
            pass
    if names:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"at": today.isoformat(), "names": names}, f, ensure_ascii=False, separators=(",", ":"))
        return names
    return doc.get("names") or {}


def pcc_awards(records, qname, since8):
    """→ [{"date","title","amount","unit"}]:該公司是「得標廠商」、標題含資安詞、日期 ≥ since8 的決標公告"""
    out = []
    for r in records or []:
        b = r.get("brief") or {}
        if b.get("type") != "決標公告" or int(r.get("date") or 0) < int(since8):
            continue
        title = b.get("title") or ""
        if not PCC_TITLE_RE.search(title):
            continue
        won = [n for n, keys in ((b.get("companies") or {}).get("name_key") or {}).items()
               if n.startswith(qname) and any("得標廠商" in k for k in keys)]
        if won:
            out.append({"date": r["date"], "title": title[:60], "amount": r.get("award_amount"), "unit": r.get("unit_name")})
    return out


def pcc_signal(stocks, today, base=".", get=None, sleep=time.sleep, fullnames=None):
    """每天每檔查一次(快取);→ ({code: [awards]}, notes)"""
    p = os.path.join(base, PCC_CACHE)
    cache = _load(p, {})
    notes, since8 = [], (today - dt.timedelta(days=PCC_DAYS)).strftime("%Y%m%d")
    if get is None:
        import requests
        s = requests.Session()
        s.headers.update(PCC_UA)
        get = lambda url, params: s.get(url, params=params, timeout=40).json()      # noqa: E731
    failed = 0
    for st_ in stocks:
        c = st_["code"]
        q = (fullnames or {}).get(c) or _query_name(st_["name"])
        if (cache.get(c) or {}).get("at") == today.isoformat():
            continue
        if failed >= 3:
            break
        try:
            j = get(PCC_API, {"query": q, "page": 1})
            cache[c] = {"at": today.isoformat(), "query": q, "awards": pcc_awards(j.get("records"), q, since8)}
        except Exception as e:      # noqa: BLE001
            failed += 1
            notes.append(f"標案 API {c} 失敗:{str(e)[:60]}")
        sleep(PCC_GAP)
    if failed >= 3:
        notes.append("標案 API 連續失敗,本次停止(用快取)")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, separators=(",", ":"))
    return {c: [a for a in (v.get("awards") or []) if str(a["date"]) >= since8] for c, v in cache.items()}, notes


def rev_12m(rev):
    vals = [v for _, _, v in sorted(rev)[-12:]]
    return sum(vals) if len(vals) == 12 else None


# ------------------------------------------------------------------ 美系法說
def us_turned_positive(lead_doc, tickers, group):
    """回 (是否轉正, 說明)。任一家:本季平均情緒 > 上季 且 > 0"""
    why = []
    for t in tickers:
        qs = sorted((lead_doc.get(t) or {}).items())
        rows = [(q, (v or {}).get(group) or {}) for q, v in qs]
        rows = [(q, r) for q, r in rows if r.get("n")]
        if len(rows) < 2:
            continue
        (q0, a), (q1, b) = rows[-2], rows[-1]
        sa, sb = a.get("sent"), b.get("sent")
        if sa is not None and sb is not None and sb > sa and sb > 0:
            why.append(f"{t} {q1} 情緒 {sb:+.2f}(上季 {sa:+.2f},{b['n']} 段)")
    return bool(why), why


# ------------------------------------------------------------------ 主函式
def cyber_lead_signals(stocks, hist_days, today, days_px, px, base=".", fm=None, pcc_get=None, sleep=time.sleep):
    """→ ({code: {"score", "parts", "tags"}}, data_limitation)"""
    limits = []
    codes = [s["code"] for s in stocks]
    fin, notes = refresh_fin(codes, fm, today, base)
    limits += notes
    if fm is None:
        limits.append("未設定 FINMIND_TOKEN:月營收 / 合約負債 / 存貨只用快取")
    lead_doc = _load(os.path.join(base, "us_transcripts", "cyber_lead.json"), {})
    if not lead_doc:
        limits.append("美系法說領先指標:尚無 FTNT / PANW / CHKP / CRWD 段落情緒資料(us_transcripts 逐季累積)")
    hw_up, hw_why = us_turned_positive(lead_doc, LEAD_HW_TICKERS, "hw")
    ai_up, ai_why = us_turned_positive(lead_doc, LEAD_AI_TICKERS, "ai")
    try:
        fn = full_names(today, base, (lambda u: []) if pcc_get is not None else None)
        pcc, pnotes = pcc_signal(stocks, today, base, pcc_get, sleep, fn)
        limits += pnotes
    except Exception as e:      # noqa: BLE001
        pcc = {}
        limits.append(f"標案資料取得失敗:{str(e)[:80]}")
    # 近 30 日 G14 新專案點名;近 3 日新聞點名
    proj, ment3 = set(), set()
    for i in range(30):
        dd = hist_days.get((today - dt.timedelta(days=i)).isoformat()) or {}
        for part in ("cnyes", "src4"):
            p = dd.get(part) or {}
            proj |= set(p.get("g14_project") or [])
            if i < 3:
                ment3 |= set(p.get("mentioned") or [])
    # 價先於量
    r20 = {}
    for c in codes:
        s = [px.get(c, {}).get(d) for d in days_px[-21:]]
        if len(s) == 21 and all(s):
            r20[c] = (s[-1] / s[0] - 1) * 100
    med = st.median(r20.values()) if r20 else None
    out = {}
    for s in stocks:
        c, parts, tags, score = s["code"], [], [], 0
        if hw_up and "G14_security_hw_platform" in (s.get("groups") or []) and s.get("purity_tier") in ("A", "B"):
            score += 30
            parts.append("美系網安品牌法說轉正 +30:" + ";".join(hw_why))
        if ai_up and s.get("ai_capability") == "reseller":
            score += 10
            parts.append("美系 AI 資安法說轉正(代理商)+10:" + ";".join(ai_why))
        acc = rev_accel((fin.get(c) or {}).get("rev") or [])
        if acc is not None:
            if acc > 10:
                score += 20
            parts.append(f"月營收加速度 {acc:+.1f} 個百分點" + (" +20" if acc > 10 else ""))
        pts, why = bs_signal(fin.get(c) or {}, is_hardware(s))
        if why:
            score += pts or 0
            parts.append(why + (f" +{pts}" if pts else ""))
        aw = pcc.get(c) or []
        if aw:
            score += 15
            amt = sum(a.get("amount") or 0 for a in aw)
            r12 = rev_12m((fin.get(c) or {}).get("rev") or [])
            big = bool(r12 and amt >= 0.1 * r12)
            if big:
                score += 10
            parts.append(f"近 {PCC_DAYS} 日資安標案得標 {len(aw)} 件、{amt / 1e6:.1f} 百萬元 +15" + (
                f"(≥ 近 12 月營收 10%)+10" if big else ""))
        if c in proj:
            score += 10
            parts.append("近 30 日新聞:新專案 / 開案 / design-win 點名 +10")
        if med is not None and c in r20 and r20[c] > med:
            vs = [px.get(c, {}).get(d) for d in days_px[-21:]]
            vol = [(px.get(c, {}).get(d + "_v")) for d in days_px[-21:]]
            vol = [v for v in vol if v]
            if len(vol) == 21 and vol[-1] > 1.5 * st.mean(vol[:-1]) and c not in ment3:
                tags.append("價先於量")
        out[c] = {"score": min(100, score), "parts": parts, "tags": tags,
                  "r20": round(r20[c], 1) if c in r20 else None}
    return out, limits
