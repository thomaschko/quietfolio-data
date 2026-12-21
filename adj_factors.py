# -*- coding: utf-8 -*-
"""
adj_factors.py — 還原價係數(Yahoo Finance,yfinance)(2026-11-15)
============================================================
FinMind 還原價資料集(TaiwanStockPriceAdj)在目前方案取不到 → 改由 Yahoo 算每檔的還原係數,
讓題材頁(Python)與 GAS(錯殺回檔、糾結突破、創新高 bootstrap)把 FinMind 未還原價乘上係數。
係數 = 還原收盤 ÷ 交易所原始收盤:
  Yahoo 的 Close 已扣除配股 / 分割(急跌反轉回測報告實測),Adj Close 再扣現金股利;
  交易所原始價(FinMind TaiwanStockPrice)兩者都沒扣 →
  factor(d) = (Adj Close(d) / Close(d)) ÷ Π(d 之後的 Stock Splits)
輸出 adj_factors.json:{"asof","source","stocks":{代號:[[起日, 係數], ...]}},係數只在除權息日改變;
  使用:找起日 ≤ 該日的最後一段;早於第一段用第一段;晚於最後一段用最後一段(通常是 1)。
股票池:bt_disloc/universe.csv.gz(上市 → .TW、上櫃 → .TWO)。
係數不合理(< 0.05 或 > 5)的個股不輸出(使用端當作未還原)。減資時舊價格要往上調,係數會 > 1(2026-11-15 修正原本 1.05 上限)。
  2026-12-21:下限 0.15 → 0.05。面額 10 元改 1 元(1 拆 10)的正確係數約 0.1,原本整檔被丟掉(華義、寶雅等 8 檔)。
第一次下載失敗的(多半是上市 / 上櫃轉板,後綴對不上)改用另一個後綴再試一次。
2026-12-21 穩定性修正(還原缺口檢查發現):
  - Yahoo 限流(HTTP 429)時同一批暫停 60 秒、同後綴最多重試 3 次(總等待上限 RL_BUDGET 秒);每批 100 → 50 檔。
    原本被限流的整批會當成「後綴錯」換後綴再抓,又被限流 → 最近幾次覆蓋數在 1,626 ~ 1,974 檔之間跳動。
  - 這次沒抓到的股票沿用上次成功抓到的係數(最多 KEEP_DAYS 天),列在 "kept"(代號 → 上次成功日);
    這是過去實際抓到的資料,不是插補,但會漏掉上次成功之後的新除權息。被判定不合理的不沿用。
  - "fetched":每檔上次成功抓到的日期。
"""
import csv
import datetime as dt
import gzip
import json
import os
import sys
import time

OUT = "adj_factors.json"
UNIVERSE = "bt_disloc/universe.csv.gz"
YEARS = 3
CHUNK = 50
FLOOR, CEIL = 0.05, 5.0
RL_WAIT, RL_TRIES, RL_BUDGET = 60, 3, 12 * 60
KEEP_DAYS = 30


def _is_rate_limit(msg):
    m = str(msg)
    return "RateLimit" in m or "Too Many Requests" in m or "429" in m


def _yf_download(syms, start):
    """→ (raw DataFrame, {symbol: 錯誤訊息})。yfinance 把每檔的錯誤記在 yf.shared._ERRORS,不會丟例外"""
    import yfinance as yf
    raw = yf.download(syms, start=start, auto_adjust=False, actions=True, group_by="ticker", threads=True, progress=False)
    errs = dict(getattr(getattr(yf, "shared", None), "_ERRORS", None) or {})
    return raw, errs


def load_universe(path=UNIVERSE):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        rd = csv.reader(f)
        next(rd, None)
        return {r[0]: (".TW" if r[2] == "twse" else ".TWO") for r in rd}


def segments(dates, adj, close, splits):
    """dates 依時間排序;splits:當天的分割 / 配股比例(0 或 NaN = 沒有)→ [[YYYY-MM-DD, factor], ...]"""
    n = len(dates)
    after = [1.0] * n                       # d 之後(不含 d)的分割連乘
    prod = 1.0
    for i in range(n - 1, -1, -1):
        after[i] = prod
        s = splits[i]
        if s and s == s and s > 0:
            prod *= s
    out = []
    for i in range(n):
        if not close[i] or close[i] != close[i] or adj[i] != adj[i]:
            continue
        f = (adj[i] / close[i]) / after[i]
        f = round(f, 6)
        if not out or abs(f / out[-1][1] - 1) > 1e-4:
            out.append([dates[i], f])
    return out


def sane(seg):
    return bool(seg) and all(FLOOR <= f <= CEIL for _, f in seg)


def _parse(raw, sym):
    """→ seg / None(沒資料)"""
    import pandas as pd
    h = raw[sym] if isinstance(raw.columns, pd.MultiIndex) else raw
    h = h.dropna(subset=["Close", "Adj Close"])
    if len(h) < 20:
        return None
    sp = h["Stock Splits"].fillna(0).tolist() if "Stock Splits" in h else [0] * len(h)
    dates = [d.strftime("%Y-%m-%d") for d in pd.to_datetime(h.index)]
    return segments(dates, h["Adj Close"].tolist(), h["Close"].tolist(), sp)


def run(code_suffix, today=None, retry_other_suffix=True, download=_yf_download, parse=_parse, sleep=time.sleep, budget=None):
    """→ (stocks, failed, dropped, n_rate_limited)。budget:限流等待秒數的共用上限(list 包一個數字,遞迴時共用)"""
    today = today or dt.date.today()
    budget = budget if budget is not None else [RL_BUDGET]
    start = (today - dt.timedelta(days=365 * YEARS + 30)).isoformat()
    stocks, dropped, failed_codes, rl_left = {}, [], [], 0
    items = sorted(code_suffix.items())
    for i in range(0, len(items), CHUNK):
        todo = items[i:i + CHUNK]
        for attempt in range(RL_TRIES + 1):
            syms = [c + s for c, s in todo]
            try:
                raw, errs = download(syms, start)
            except Exception as e:
                raw, errs = None, {sym: str(e) for sym in syms}
            limited = []
            for c, s in todo:
                sym = c + s
                err = errs.get(sym)
                seg = None
                if raw is not None and not (err and _is_rate_limit(err)):
                    try:
                        seg = parse(raw, sym)
                    except Exception:
                        seg = None
                if seg is not None:
                    if sane(seg):
                        stocks[c] = seg
                    else:
                        dropped.append(c)
                elif err and _is_rate_limit(err):
                    limited.append((c, s))
                else:
                    failed_codes.append(c)
            if not limited:
                break
            if attempt == RL_TRIES or budget[0] < RL_WAIT:
                rl_left += len(limited)                    # 限流重試用完:不換後綴(後綴沒錯),這次算失敗 → 沿用舊係數
                break
            print("  ⚠ 限流 %d 檔,等 %d 秒重試(第 %d 次)" % (len(limited), RL_WAIT, attempt + 1))
            budget[0] -= RL_WAIT
            sleep(RL_WAIT)
            todo = limited
        print("  %d/%d,可用 %d" % (min(i + CHUNK, len(items)), len(items), len(stocks)))
        sleep(1.5)
    failed = len(failed_codes) + rl_left
    if retry_other_suffix and failed_codes:
        other = {c: (".TWO" if code_suffix[c] == ".TW" else ".TW") for c in failed_codes}
        s2, f2, d2, rl2 = run(other, today, False, download, parse, sleep, budget)
        print("  換後綴重試 %d 檔,補到 %d 檔" % (len(other), len(s2)))
        stocks.update(s2)
        dropped += d2
        failed = f2 + rl_left
        rl_left += rl2
    return stocks, failed, dropped, rl_left


def merge(fresh, dropped, old, universe, today):
    """這次抓到的為主;沒抓到(且沒被判定不合理)的沿用上次成功的係數,最多 KEEP_DAYS 天 → (stocks, fetched, kept)"""
    t = today.isoformat()
    old_stocks = (old or {}).get("stocks") or {}
    old_fetched = (old or {}).get("fetched") or {}
    old_asof = (old or {}).get("asof")
    stocks = dict(fresh)
    fetched = {c: t for c in fresh}
    kept = {}
    bad = set(dropped)
    for c, seg in old_stocks.items():
        if c in stocks or c in bad or c not in universe:
            continue
        last = old_fetched.get(c) or old_asof
        if not last:
            continue
        try:
            age = (today - dt.date.fromisoformat(last)).days
        except ValueError:
            continue
        if age <= KEEP_DAYS and sane(seg):
            stocks[c] = seg
            fetched[c] = last
            kept[c] = last
    return stocks, fetched, kept


def main():
    cs = load_universe()
    fresh, failed, dropped, n_rl = run(cs)
    if len(fresh) < 0.6 * len(cs):
        print(json.dumps({"status": "too_few", "n": len(fresh), "universe": len(cs), "rate_limited": n_rl}, ensure_ascii=False))
        return 0                                         # 不覆蓋舊檔
    try:
        old = json.load(open(OUT, encoding="utf-8"))
    except Exception:
        old = None
    today = dt.date.today()
    stocks, fetched, kept = merge(fresh, dropped, old, set(cs), today)
    doc = {"asof": today.isoformat(), "source": "Yahoo Finance(yfinance,Adj Close ÷ Close ÷ 之後的 Stock Splits)",
           "note": "係數 × 交易所原始價 = 還原價;只在除權息日改變。kept = 這次沒抓到、沿用上次成功的係數(代號 → 上次成功日),"
                   "會漏掉那天之後的新除權息", "n_fresh": len(fresh), "kept": kept, "fetched": fetched, "stocks": stocks}
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)
    sample = {c: stocks.get(c) for c in ("2330", "2454", "3081", "3665", "3026")}
    print(json.dumps({"status": "ok", "n": len(stocks), "n_fresh": len(fresh), "n_kept": len(kept), "rate_limited": n_rl,
                      "universe": len(cs), "failed": failed, "n_dropped": len(dropped), "dropped": dropped[:20],
                      "n_up": sum(1 for v in stocks.values() if any(f > 1.0001 for _, f in v)),
                      "with_events": sum(1 for v in stocks.values() if len(v) > 1), "sample": sample}, ensure_ascii=False)[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
