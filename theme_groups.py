# -*- coding: utf-8 -*-
"""題材分組關鍵詞引擎 v2026-12-22-cyber —— 通用(config/themes/*.json),第一個使用者是「資安」。

比對規則(config.match_rules):
- 含中日韓字的詞:去掉空白後子字串比對(「NIST 認證」= 「NIST認證」);詞的頭尾若是英數字,前後不可緊鄰英數字(OT資安 不中 BOT資安)
- 純英數詞(PQC、SOC、OT…):單字邊界 + 大小寫敏感(OT 不中 HOT / BOT)
- aliases 與 term 視為同一詞;requires_any 同句;group_requires_any 該組任一詞都要同句含其一
- 每篇文章每組最多 1 次,取命中詞最高的 w;單篇單組分數 = group.weight × w
扣分:global_negative_terms 同句 → 該句的命中改計負分;組的 penalty_terms 同句且同句提到該組個股 / 觀察名單股 → 該組扣分、該股計負分
受害者:victim_detection 的 trigger 與上市櫃公司名同句 → victim(不入受惠名單)
v2026-12-06(規格 §6b-3~6b-6):
- groups[].no_stock_map(G15 量子連動):只計組分數,不映射受惠股
- stocks[].pqc_embedded 且 purity_tier N:該組命中的那一句要含 PQC / 後量子 / 安全開機才給分(規格受惠)
- unlisted_entities:未上市實體名稱與任一組關鍵詞同句 → 計入它的組(w = ENTITY_W),proxy_codes 個股得該組分數 × PROXY_MULT
- risk_flags:命中 RISK_TERMS(PQC-upgradable / 可升級PQC)→ firmware_upgrade_reduces_refresh
v2026-12-22(規格 §6b-7):
- vendor_victim_rule:stocks[].vendor_victim_terms(Airoha / QNAP / Realtek…)與 G05 victim triggers 或 extra_triggers
  (漏洞 / CVE / 後門 / 修補 / 遭利用)同句 → 該股標 victim(kind=vendor,附句中 CVE 編號),計 penalty(-1.0)
- 受害者優先:一篇文章裡被標 victim 的股票,這篇的正面映射分全部不計,只留 _victim 負分
只描述,不構成買賣建議。
"""
import math
import re

VERSION = "v2026-12-22-cyber"
SENT_SPLIT = re.compile(r"[。！？；\n!?;]+")
CJK = re.compile(r"[㐀-鿿豈-﫿]")
ALNUM = "A-Za-z0-9"
# 公司簡稱同時是常用詞 → 受害者偵測不用(2026-12-02 實測:「大量」3167 被「大量資料外洩」誤判)
EMBEDDED_REQ = ["PQC", "後量子", "安全開機"]
ENTITY_W = 0.6            # 未上市實體帶動的組分數 = group.weight × 0.6(規格未定,事先設定)
PROXY_MULT = 0.3          # 規格 §6b-6:proxy 個股得 0.3 倍映射分
RISK_TERMS = {"PQC-upgradable": "firmware_upgrade_reduces_refresh"}
CVE_RE = re.compile(r"CVE-\d{4}-\d{4,}")
VICTIM_PENALTY = -1.0
COMMON_WORD_NAMES = {"大量", "統一", "全家", "大同", "中華", "台灣", "國產", "新光", "遠東", "大眾", "第一"}


def sentences(text):
    return [s.strip() for s in SENT_SPLIT.split(text or "") if s.strip()]


def _compile(term):
    """回 (pattern, needs_nospace)。純英數:原句、單字邊界、大小寫敏感;含中文:去空白後比對,頭尾英數加邊界"""
    t = term.strip()
    if CJK.search(t):
        t2 = re.sub(r"\s+", "", t)
        pre = f"(?<![{ALNUM}])" if re.match(f"[{ALNUM}]", t2) else ""
        post = f"(?![{ALNUM}])" if re.search(f"[{ALNUM}]$", t2) else ""
        return re.compile(pre + re.escape(t2) + post), True
    return re.compile(f"(?<![{ALNUM}])" + re.escape(t) + f"(?![{ALNUM}])"), False


class Matcher:
    def __init__(self):
        self._cache = {}

    def has(self, term, sent, sent_ns=None):
        if term not in self._cache:
            self._cache[term] = _compile(term)
        pat, ns = self._cache[term]
        if ns:
            return bool(pat.search(sent_ns if sent_ns is not None else re.sub(r"\s+", "", sent)))
        return bool(pat.search(sent))

    def any(self, terms, sent, sent_ns=None):
        return next((t for t in (terms or []) if self.has(t, sent, sent_ns)), None)


def stock_names(stock):
    names = [stock["name"]] + list(stock.get("aliases") or [])
    if stock["name"].endswith("-KY"):
        names.append(stock["name"][:-3])
    return [n for n in dict.fromkeys(names) if n]


def victim_codes(sn, company_names):
    """句中出現的公司代號;名稱整段落在另一家公司名稱裡的不算(2026-12-23 實測:「國泰金」裡的「泰金」6629 被誤判)"""
    spans = []
    for code, names in company_names.items():
        for n in names:
            if n in COMMON_WORD_NAMES:
                continue
            for mt in re.finditer(re.escape(n), sn):
                spans.append((mt.start(), mt.end(), code))
    out = []
    for a, b, code in spans:
        inside = any(a2 <= a and b <= b2 and (b2 - a2) > (b - a) and c2 != code for a2, b2, c2 in spans)
        if not inside and code not in out:
            out.append(code)
    return out


def score_article(text, cfg, m=None, company_names=None):
    """單篇文章 → {"groups": {gid: {"score", "term", "w"}}, "stock_hits": {code: {gid: score}}, "mentioned": set(code),
                   "victims": [{"code","name","trigger"}], "flags": [...]}"""
    m = m or Matcher()
    sents = [(s, re.sub(r"\s+", "", s)) for s in sentences(text)]
    groups_out, stock_hits, mentioned, victims, flags = {}, {}, set(), [], []
    best_sent, kw_sents, risk = {}, set(), []
    stocks = [s for s in cfg.get("stocks", []) if s.get("code")]
    watch = cfg.get("watch_negative_stocks", [])
    gneg = cfg.get("global_negative_terms", [])

    def names_in(sent, sent_ns, lst):
        return [s for s in lst if any(m.has(n, sent, sent_ns) for n in stock_names(s))]

    for s, sn in sents:
        for st in names_in(s, sn, stocks):
            mentioned.add(st["code"])
    for g in cfg["groups"]:
        best = None
        for s, sn in sents:
            if g.get("group_requires_any") and not m.any(g["group_requires_any"], s, sn):
                continue
            for kw in g["keywords"]:
                terms = [kw["term"]] + list(kw.get("aliases") or [])
                hit = m.any(terms, s, sn)
                if not hit:
                    continue
                if kw.get("requires_any") and not m.any(kw["requires_any"], s, sn):
                    continue
                neg = bool(m.any(gneg, s, sn))
                sc = g["weight"] * kw["w"] * (-1 if neg else 1)
                kw_sents.add(sn)
                if kw["term"] in RISK_TERMS and not neg:
                    risk.append({"flag": RISK_TERMS[kw["term"]], "group": g["id"], "term": hit, "sentence": s[:80]})
                if best is None or abs(sc) > abs(best["score"]) or (abs(sc) == abs(best["score"]) and sc < best["score"]):
                    best = {"score": round(sc, 4), "term": kw["term"], "w": kw["w"], "negated": neg}
                    best_sent[g["id"]] = (s, sn)
        # 組的扣分詞:同句提到該組個股或觀察名單股才算(避免無關新聞的「搜索」「羈押」扣到整個題材)
        for s, sn in sents:
            p = m.any(g.get("penalty_terms"), s, sn)
            if not p:
                continue
            who = [x for x in names_in(s, sn, stocks + watch) if g["id"] in (x.get("groups") or [])]
            if not who:
                continue
            pen = -g["weight"] * 1.0
            best = {"score": round(pen, 4), "term": p, "w": 1.0, "negated": True, "penalty": True}
            for x in who:
                if x.get("code"):
                    stock_hits.setdefault(x["code"], {})[g["id"]] = round(pen, 4)
            flags.append({"group": g["id"], "penalty": p, "stocks": [x["name"] for x in who]})
            break
        if best:
            groups_out[g["id"]] = best
        # 受害者
        vd = g.get("victim_detection")
        if vd and company_names:
            gterms = [t for kw in g["keywords"] for t in [kw["term"]] + list(kw.get("aliases") or [])]
            for s, sn in sents:
                trig = m.any(vd.get("triggers"), s, sn)
                # 2026-12-02 實測:「受害」常是「受害於缺料」→ 同句還要有本組事件詞(駭客攻擊 / 遭駭 / 勒索軟體 / 資料外洩…)
                if not trig or not m.any(gterms, s, sn):
                    continue
                for code in victim_codes(sn, company_names):
                    victims.append({"code": code, "name": company_names[code][0], "trigger": trig, "sentence": s[:80]})
    # 未上市實體(§6b-6):名稱與任一組關鍵詞同句 → 計入它的組;proxy 個股得 0.3 倍
    gw = {g["id"]: g for g in cfg["groups"]}
    entities, proxy = [], {}
    for ent in cfg.get("unlisted_entities") or []:
        names = [ent["name"]] + list(ent.get("aliases") or [])
        hit_s = next(((s, sn) for s, sn in sents if sn in kw_sents and m.any(names, s, sn)), None)
        if not hit_s:
            continue
        entities.append({"name": ent["name"], "groups": ent.get("groups") or [], "proxy_codes": ent.get("proxy_codes") or []})
        for gid in ent.get("groups") or []:
            if gid not in gw:
                continue
            sc = round(gw[gid]["weight"] * ENTITY_W, 4)
            cur = groups_out.get(gid)
            if cur is None or (cur["score"] > 0 and not cur.get("penalty") and cur["score"] < sc):
                groups_out[gid] = {"score": sc, "term": ent["name"], "w": ENTITY_W, "negated": False, "entity": True}
                best_sent[gid] = hit_s
            gsc = groups_out[gid]["score"]
            if gsc > 0:
                for c in ent.get("proxy_codes") or []:
                    proxy.setdefault(c, {})[gid] = max(proxy.get(c, {}).get(gid, 0), round(gsc * PROXY_MULT, 4))
    # 受惠股:組命中 → 該組個股得分(負分組不加);文章點名再 +0.5
    for gid, r in groups_out.items():
        if r["score"] <= 0 or r.get("penalty") or gw.get(gid, {}).get("no_stock_map"):
            continue
        for st in stocks:
            if gid in (st.get("groups") or []):
                bs, bsn = best_sent.get(gid, ("", ""))     # 2026-12-23 修:英數詞要用原句比對(去空白後「based PQC」會黏成 basedPQC)
                if st.get("pqc_embedded") and st.get("purity_tier") == "N" and not m.any(EMBEDDED_REQ, bs, bsn):
                    continue                    # 規格受惠股:同句沒有 PQC / 後量子 / 安全開機 → 不計分
                stock_hits.setdefault(st["code"], {})
                stock_hits[st["code"]][gid] = max(stock_hits[st["code"]].get(gid, 0), r["score"])
    for c, gs in proxy.items():
        for gid, v in gs.items():
            k = gid + "@proxy"
            stock_hits.setdefault(c, {})
            if gid not in stock_hits[c]:
                stock_hits[c][k] = max(stock_hits[c].get(k, 0), v)
    # 廠商漏洞(§6b-7):vendor_victim_terms 與 victim trigger / extra_triggers 同句 → victim
    vr = cfg.get("vendor_victim_rule") or {}
    vtrig = [t for g in cfg["groups"] for t in ((g.get("victim_detection") or {}).get("triggers") or [])]
    vtrig += list(vr.get("extra_triggers") or [])
    seen_v = {v["code"] for v in victims}
    for st in stocks:
        terms = st.get("vendor_victim_terms")
        if not terms or st["code"] in seen_v:
            continue
        for s, sn in sents:
            vt, trig = m.any(terms, s, sn), m.any(vtrig, s, sn)
            if vt and trig:
                victims.append({"code": st["code"], "name": st["name"], "trigger": trig, "term": vt, "kind": "vendor",
                                "cve": sorted(set(CVE_RE.findall(s))), "sentence": s[:80]})
                seen_v.add(st["code"])
                break
    # 受害者優先:這篇被標 victim 的股票不拿正面分,改計 penalty
    pen = vr.get("penalty", VICTIM_PENALTY)
    for v in victims:
        stock_hits[v["code"]] = {"_victim": pen}
        v.setdefault("kind", "incident")
        v["penalty"] = pen
    return {"groups": groups_out, "stock_hits": stock_hits, "mentioned": mentioned,
            "victims": victims, "flags": flags, "entities": entities, "risk_flags": risk}


def decay_factor(half_life_days, gap_days=1):
    return 0.5 ** (gap_days / half_life_days)


def accumulate(prev_value, prev_date, today_raw, today, half_life):
    """score_t = today + score_prev × 0.5^(gap/half_life)(gap = 日曆天,缺日照衰減)"""
    if prev_value is None or prev_date is None:
        return today_raw
    gap = max(1, (today - prev_date).days)
    return today_raw + prev_value * decay_factor(half_life, gap)


def surge_stats(series, today_value, min_days=20):
    """series = 前 20 天的值(不含今天)。回 ratio、z;不滿 min_days → None 並標樣本不足"""
    vals = [v for v in series if v is not None]
    if len(vals) < min_days:
        return {"ratio": None, "z": None, "baseline_days": len(vals), "insufficient": True}
    mu = sum(vals) / len(vals)
    sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals))
    return {"ratio": round(today_value / mu, 2) if mu > 0 else None,
            "z": round((today_value - mu) / sd, 2) if sd > 0 else None,
            "baseline_mean": round(mu, 3), "baseline_days": len(vals), "insufficient": False}
