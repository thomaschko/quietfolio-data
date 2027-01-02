# -*- coding: utf-8 -*-
"""
source_health.py — 資料來源健康檢查(2026-12-28 新增;event-theme.yml 在 daily_digest / daily_report 之後執行)
============================================================
輸出 source_health.json,每筆 {key, label, status(ok / warn / stale / skip), last_ok, detail}。
GAS Freshness.js 讀這份檔,把 warn / stale 併進 status.json;daily_digest.json 也放一份摘要(source_health)。

檢查項目:
  sellside_<src>   sellside_insights.json 各來源 status != ok → warn;連續失敗天數(fail_dates)≥ 3 → stale
  buyback_<mk>     buyback_signals.json 各市場 ok=false → warn
  broker_parse     broker_coverage.json parse_fail / (parse_ok + parse_fail) > 0.4 → warn
  broker_codes     broker_coverage.json 有不在上市櫃代號表的代號 → warn
  margin_index     daily.json marginDrop.twseMarketChangePct 與 theme_page/cache/_TAIEX.json 同日漲跌幅差 > 1 個百分點 → warn
  flowradar_dates  daily.json flowRadar 的 twse_top 與 tpex_top 日期不同 → warn
  mainforce_empty  (2027-01-02)daily.json mainForce 的 qualified = 0 或 topBuy、topSell 都空 → stale
  branchflow_empty daily.json branchFlow 的 universe = 0 或 ranking 每列 buy、sell、netBuy 都是 0 → stale
  (2027-01-02)daily.json 的 updated 不是今天(台北)→ margin_index / flowradar_dates / branchflow_empty 標 pending「待更新」,
                   不拿前一天的 daily.json 下判斷;source-health.yml 在 daily.json 推送後會再跑一次
  broker_parse     (2027-01-02 改)只算「有 4 位數字、對不到代號表」的檔名:parse_fail_digit / (parse_ok + parse_fail_digit) > 0.4
  trading_day      平日 16:00 後 price_history 與 insti_daily 都沒有當天檔案(且不在休市日清單)→ warn,
                   並在 event_theme_raw.json 的 window 加 trading_day_uncertain: true
只檢查與描述,不修改來源資料(event_theme_raw.json 只加一個旗標)。
============================================================
"""
import datetime as dt
import json
import os
import sys

VERSION = "v2027-01-02-health"
OUT = "source_health.json"
TPE = dt.timezone(dt.timedelta(hours=8))
STALE_FAIL_DAYS = 3
BROKER_FAIL_RATIO = 0.4
INDEX_DIFF_PP = 1.0
UNCERTAIN_AFTER_HHMM = 1600


def _load(base, p, default=None):
    try:
        with open(os.path.join(base, p), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _item(key, label, status, last_ok=None, detail=None):
    return {"key": key, "label": label, "status": status, "last_ok": last_ok, "detail": detail}


def _d8(x):
    s = "".join(ch for ch in str(x or "") if ch.isdigit())
    return s[:8] if len(s) >= 8 else None


# ------------------------------------------------------------------ 各項檢查
SELLSIDE_LABEL = {"db": "投行觀點 Deutsche Bank", "ms": "投行觀點 Morgan Stanley", "hsbc": "投行觀點 HSBC"}


def check_sellside(ss, hist):
    out = []
    state = (hist or {}).get("source_state") or {}
    for src, v in ((ss or {}).get("sources") or {}).items():
        fails = (state.get(src) or {}).get("fail_dates") or []
        st = v.get("status")
        if len(fails) >= STALE_FAIL_DAYS or st == "stale":
            status = "stale"
        elif st != "ok":
            status = "warn"
        else:
            status = "ok"
        detail = None
        if status != "ok":
            detail = f"status={st}、連續失敗 {len(fails)} 天" + (f"(自 {fails[0]})" if fails else "")
            if v.get("errors"):
                detail += ";" + "; ".join(str(e) for e in v["errors"])[:160]
        out.append(_item(f"sellside_{src}", SELLSIDE_LABEL.get(src, f"投行觀點 {src}"), status, v.get("last_ok"), detail))
    return out


def check_buyback(bb):
    out = []
    for mk, v in ((bb or {}).get("sources") or {}).items():
        ok = bool(v.get("ok"))
        last_ok = (v.get("last_ok") or (bb or {}).get("generated_at")) if ok else v.get("stale_from")
        out.append(_item(f"buyback_{mk}", f"庫藏股公告 {'上市' if mk == 'twse' else '上櫃' if mk == 'tpex' else mk}",
                         "ok" if ok else "warn", last_ok,
                         None if ok else f"{v.get('err') or '失敗'}(嘗試 {v.get('attempts', '?')} 次)"))
    return out


def check_broker(bc, code_names):
    out = []
    if not bc:
        return [_item("broker_parse", "券商覆蓋 檔名解析", "skip", None, "沒有 broker_coverage.json")]
    ok_n = bc.get("parse_ok") or 0
    if "parse_fail_digit" in bc:
        # 2027-01-02:只算有 4 位數字、對不到代號表的檔名(沒數字的產業 / 總經報告不算失敗)
        fail_n = bc.get("parse_fail_digit") or 0
        tot = ok_n + fail_n
        ratio = fail_n / tot if tot else 0.0
        extra = (f";其中數字在代號表但名稱對不上 {bc.get('parse_fail_digit_in_table') or 0}、"
                 f"只有年份 {bc.get('parse_fail_digit_year_only') or 0};全部失敗 {bc.get('parse_fail') or 0}")
        detail = f"有代號數字的檔名解析失敗 {fail_n}/{tot}({ratio:.0%}){extra}" if tot else "沒有解析統計"
    else:
        fail_n = bc.get("parse_fail") or 0
        tot = ok_n + fail_n
        ratio = fail_n / tot if tot else 0.0
        detail = (f"解析失敗 {fail_n}/{tot}({ratio:.0%});舊版統計,GAS 部署後改算有代號數字的檔名" if tot else "沒有解析統計")
    out.append(_item("broker_parse", "券商覆蓋 檔名解析", "warn" if ratio > BROKER_FAIL_RATIO else "ok", bc.get("generated_at"), detail))
    if code_names:
        bad = sorted({str(c.get("code")) for c in bc.get("coverage") or [] if str(c.get("code")) not in code_names})
        out.append(_item("broker_codes", "券商覆蓋 代號", "warn" if bad else "ok", bc.get("generated_at"),
                         ("不在上市櫃代號表:" + "、".join(bad)) if bad else None))
    else:
        out.append(_item("broker_codes", "券商覆蓋 代號", "skip", None, "代號表讀不到"))
    return out


def index_change_pct(px, d8):
    """px = [[YYYY-MM-DD, 收盤], …] → d8 當天相對前一筆的漲跌幅(%);沒有該日 → None"""
    rows = sorted((_d8(r[0]), float(r[1])) for r in px or [] if _d8(r[0]) and r[1])
    for i, (d, v) in enumerate(rows):
        if d == d8 and i > 0 and rows[i - 1][1]:
            return round((v / rows[i - 1][1] - 1) * 100, 2)
    return None


def check_margin_index(daily, taiex):
    md = (daily or {}).get("marginDrop") or {}
    d8 = _d8(md.get("marginDate"))
    have = md.get("twseMarketChangePct")
    ref = index_change_pct((taiex or {}).get("px"), d8) if d8 else None
    if have is None or ref is None:
        return [_item("margin_index", "融資增減 大盤漲跌幅", "skip", md.get("generated"),
                      f"沒有可比對的資料(marginDate={md.get('marginDate')}、加權指數 {'有' if ref is not None else '無'}該日)")]
    diff = abs(float(have) - ref)
    return [_item("margin_index", "融資增減 大盤漲跌幅", "warn" if diff > INDEX_DIFF_PP else "ok", md.get("generated"),
                  f"{md.get('marginDate')} twseMarketChangePct {have}% vs 加權指數 {ref:+.2f}%(差 {diff:.2f} 個百分點)")]


def check_flowradar(daily):
    fr = (daily or {}).get("flowRadar") or {}
    tw = _d8((fr.get("twse_top") or [{}])[0].get("日期")) if fr.get("twse_top") else None
    tp = _d8((fr.get("tpex_top") or [{}])[0].get("日期")) if fr.get("tpex_top") else None
    if not tw or not tp:
        return [_item("flowradar_dates", "金流雷達 上市/上櫃日期", "skip", fr.get("generated"), "上市或上櫃沒有資料")]
    same = tw == tp
    return [_item("flowradar_dates", "金流雷達 上市/上櫃日期", "ok" if same else "warn", min(tw, tp),
                  None if same else f"上市 {tw}、上櫃 {tp}(上櫃{'落後' if tp < tw else '超前'})")]


def branchflow_empty(bf):
    """universe 為 0,或 ranking 每列 buy、sell、netBuy 都是 0 → True"""
    if not bf:
        return True
    rk = bf.get("ranking") or []
    # 2026-12-29:histock 改版後沒有買賣張(buy/sell 都是 0)→ netBuy 也全 0 才算空
    allzero = not rk or all(not (r.get("buy") or 0) and not (r.get("sell") or 0) and not (r.get("netBuy") or 0) for r in rk)
    return not (bf.get("universe") or 0) or allzero


def check_branchflow(daily):
    bf = (daily or {}).get("branchFlow") or {}
    if not bf:
        return [_item("branchflow_empty", "券商分點", "skip", None, "daily.json 沒有 branchFlow")]
    empty = branchflow_empty(bf)
    rk = bf.get("ranking") or []
    return [_item("branchflow_empty", "券商分點", "stale" if empty else "ok", bf.get("branchDate"),
                  (f"branchDate {bf.get('branchDate')}:universe {bf.get('universe')}、ranking {len(rk)} 列全為 0"
                   f"、stockFocus {len(bf.get('stockFocus') or [])} 檔") if empty else None)]


def check_trading_day(base, now):
    import trading_calendar as TC
    today = now.date()
    d8 = today.strftime("%Y%m%d")
    hm = now.hour * 100 + now.minute
    if today.weekday() >= 5 or hm < UNCERTAIN_AFTER_HHMM:
        return [_item("trading_day", "今日是否開盤", "skip", None, "週末或 16:00 前不檢查")], False
    if not TC.is_trading_day(d8, base=base):
        return [_item("trading_day", "今日是否開盤", "ok", None, f"{today} 在休市日清單")], False
    has = [sub for sub in ("price_history", "insti_daily") if os.path.exists(os.path.join(base, sub, d8 + ".json"))]
    if has:
        return [_item("trading_day", "今日是否開盤", "ok", today.isoformat(), "有 " + "、".join(has))], False
    return [_item("trading_day", "今日是否開盤", "warn", None,
                  f"{today} 平日 16:00 後 price_history 與 insti_daily 都沒有當天檔案:可能是休市日表沒列到的假日,或資料延遲")], True


def mark_radar_uncertain(base):
    p = os.path.join(base, "event_theme_raw.json")
    raw = _load(base, "event_theme_raw.json")
    if not isinstance(raw, dict):
        return False
    raw.setdefault("window", {})["trading_day_uncertain"] = True
    with open(p, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)
    return True


# ------------------------------------------------------------------ 主流程
DAILY_ITEMS = (("margin_index", "融資增減 大盤漲跌幅"), ("flowradar_dates", "金流雷達 上市/上櫃日期"),
               ("branchflow_empty", "券商分點"), ("mainforce_empty", "最大分點排行"))


def check_mainforce(daily):
    """2027-01-02:qualified 0,或 topBuy、topSell 都空 → stale(12/31 histock 改版,空資料覆寫了 12/30)"""
    mf = (daily or {}).get("mainForce")
    if not mf:
        return [_item("mainforce_empty", "最大分點排行", "skip", None, "daily.json 沒有 mainForce")]
    empty = (not mf.get("qualified")) or (not mf.get("topBuy") and not mf.get("topSell"))
    return [_item("mainforce_empty", "最大分點排行", "stale" if empty else "ok", mf.get("mainForceDate"),
                  (f"資料是空的(qualified {mf.get('qualified') or 0}、買超 {len(mf.get('topBuy') or [])}、"
                   f"賣超 {len(mf.get('topSell') or [])})") if empty else None)]


def daily_updated_date(daily):
    """daily.json 的 updated(UTC ISO)→ 台北日期;沒有 → None"""
    u = (daily or {}).get("updated")
    if not u:
        return None
    try:
        t = dt.datetime.fromisoformat(str(u).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.astimezone(TPE).date()


def pending_daily_items(daily_day):
    why = f"待更新:daily.json 是 {daily_day.isoformat()} 的" if daily_day else "待更新:daily.json 沒有 updated"
    return [_item(k, lab, "pending", None, why + ",22:30 推送後重跑") for k, lab in DAILY_ITEMS]


def run(base=".", now=None, code_names=None, write_digest=True):
    now = now or dt.datetime.now(TPE)
    if code_names is None:
        try:
            import daily_digest as DG
            code_names, _ = DG.load_code_names(base)
        except Exception:       # noqa: BLE001
            code_names = {}
    daily = _load(base, "daily.json", {})
    daily_day = daily_updated_date(daily)
    items = []
    items += check_sellside(_load(base, "sellside_insights.json"), _load(base, "sellside_insights_history.json"))
    items += check_buyback(_load(base, "buyback_signals.json"))
    items += check_broker(_load(base, "broker_coverage.json"), code_names)
    if daily_day == now.astimezone(TPE).date():
        items += check_margin_index(daily, _load(base, os.path.join("theme_page", "cache", "_TAIEX.json")))
        items += check_flowradar(daily)
        items += check_branchflow(daily)
        items += check_mainforce(daily)
    else:
        items += pending_daily_items(daily_day)
    td_items, uncertain = check_trading_day(base, now)
    items += td_items
    if uncertain:
        mark_radar_uncertain(base)
    bad = [x for x in items if x["status"] in ("warn", "stale")]
    out = {"version": VERSION, "generated_at": now.isoformat(timespec="seconds"), "items": items,
           "daily_json_date": daily_day.isoformat() if daily_day else None,
           "summary": {"warn": sum(x["status"] == "warn" for x in items), "stale": sum(x["status"] == "stale" for x in items),
                       "bad": [{k: x[k] for k in ("key", "label", "status", "detail")} for x in bad]},
           "notes": ["只檢查與描述,不修改來源資料", "warn = 來源有異常但仍有資料;stale = 資料已停在舊日期或是空的",
                     "pending = 待更新:daily.json 還不是今天的,22:30 推送後 source-health.yml 會重跑"]}
    with open(os.path.join(base, OUT), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    if write_digest:
        attach_to_digest(base, out)
    return out


def attach_to_digest(base, out):
    """daily_digest.json 加 source_health 摘要(daily_digest.source_health_summary)"""
    p = os.path.join(base, "daily_digest.json")
    dg = _load(base, "daily_digest.json")
    if not isinstance(dg, dict):
        return False
    import daily_digest as DG
    dg["source_health"] = DG.source_health_summary(out)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(dg, f, ensure_ascii=False, indent=2)
    return True


if __name__ == "__main__":
    o = run()
    print(f"[health] {VERSION} warn {o['summary']['warn']} stale {o['summary']['stale']}")
    for x in o["items"]:
        if x["status"] != "ok":
            print(f"  {x['status']:5} {x['key']:18} {x['label']}:{x['detail']}")
    sys.exit(0)
