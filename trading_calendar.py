# -*- coding: utf-8 -*-
"""
trading_calendar.py — 台股交易日曆(只讀 repo 內現有檔案,不連網;2026-10-26 新增)
============================================================
repo 沒有正式的交易日曆(intl_rank_core / price_stage 只排除週末,不認得國定假日),
改用「實際有開盤資料的日子」:
  price_history/YYYYMMDD.json(price_stage.py 每天的全市場收盤快照,保留約 45 天)
  price_history/backfill.json 裡出現過的日期(個股補抓的月成交資料,回溯較久)
  insti_daily/YYYYMMDD.json(GAS ChipDataPush 推的 T86/TPEx 法人買賣超,只有交易日才有)
有檔案的日子 = 交易日(確定)。
沒有檔案的平日 = 「無法確認」,不是「非交易日」:price_history 會缺天
  (例如 2026-10-23 週五當天快照就沒存到),所以不能把缺檔當成休市。
週末 = 非交易日(台股沒有週末補開盤以外的例外;補班日若真的開盤,快照會有檔案 → 仍判為交易日)。
============================================================
"""
import os
import re
import glob
import json
import datetime as dt

DAY_RE = re.compile(r"^(20\d{6})\.json$")
HOLIDAYS_FILE = os.path.join("config", "tw_market_holidays.json")   # 2026-12-28:證交所 API 沒涵蓋的休市日


def _load_holiday_cfg(base="."):
    try:
        with open(os.path.join(base, HOLIDAYS_FILE), encoding="utf-8") as f:
            return json.load(f) or {}
    except (OSError, ValueError):
        return {}


def fixed_holiday_dates(cfg, years):
    """fixed_mmdd × 年份 → set('YYYYMMDD');只套用 fixed_mmdd_from_year(預設 2026)以後的年份。
    12/25 是 2025 年才恢復放假(2024-12-25 照常交易),往前套會把真的交易日刪掉。"""
    start = int(cfg.get("fixed_mmdd_from_year") or 2026)
    out = set()
    for y in years:
        if y < start:
            continue
        for mmdd in cfg.get("fixed_mmdd") or []:
            s = f"{y}{mmdd}"
            try:
                dt.datetime.strptime(s, "%Y%m%d")
                out.add(s)
            except ValueError:
                pass
    return out


def extra_holidays(base=".", years=None):
    """→ set('YYYYMMDD'):config/tw_market_holidays.json 的休市日 = dates 清單 ∪ fixed_mmdd(每年固定)。
    years 預設是 fixed_mmdd_from_year 到明年。"""
    cfg = _load_holiday_cfg(base)
    out = set()
    for r in cfg.get("dates") or []:
        try:
            out.add(_norm(r.get("date") if isinstance(r, dict) else r))
        except ValueError:
            pass
    if years is None:
        years = range(int(cfg.get("fixed_mmdd_from_year") or 2026), dt.date.today().year + 2)
    return out | fixed_holiday_dates(cfg, years)


def _norm(d):
    """'YYYYMMDD' / 'YYYY-MM-DD' / date → 'YYYYMMDD'。"""
    if isinstance(d, dt.date):
        return d.strftime("%Y%m%d")
    s = re.sub(r"\D", "", str(d or ""))
    if len(s) != 8:
        raise ValueError(f"日期格式不對:{d!r}")
    return s


def known_trading_days(base="."):
    """→ set('YYYYMMDD'):repo 內有實際開盤資料的日子。"""
    days = set()
    for sub in ("price_history", "insti_daily"):
        for p in glob.glob(os.path.join(base, sub, "*.json")):
            m = DAY_RE.match(os.path.basename(p))
            if m:
                days.add(m.group(1))
    try:
        with open(os.path.join(base, "price_history", "backfill.json"), encoding="utf-8") as f:
            for per_code in json.load(f).values():
                days.update(k for k in per_code if re.fullmatch(r"20\d{6}", k))
    except (OSError, ValueError, AttributeError):
        pass
    return days - extra_holidays(base)


def check_trading_day(d, days, base="."):
    """→ 'ok'(有開盤資料)/ 'unverified'(平日但沒有資料,無法確認)。週末、config 列的休市日 → ValueError。"""
    s = _norm(d)
    if s in extra_holidays(base):
        raise ValueError(f"{s} 是休市日({HOLIDAYS_FILE}),不是交易日")
    if s in days:
        return "ok"
    if dt.datetime.strptime(s, "%Y%m%d").weekday() >= 5:
        raise ValueError(f"{s} 是週末,不是交易日")
    return "unverified"


def trading_days_between(after, upto, days):
    """(after, upto] 之間 repo 內確定的交易日(由舊到新)。after 不含、upto 含。"""
    a, b = _norm(after), _norm(upto)
    return sorted(x for x in days if a < x <= b)


def is_trading_day(d, days=None, base="."):
    """True = 確定或可能是交易日(平日、不在休市日清單);False = 週末或 config 列的休市日。
    days 有給時,有開盤資料的日子一律 True。"""
    s = _norm(d)
    if days and s in days:
        return True
    if dt.datetime.strptime(s, "%Y%m%d").weekday() >= 5:
        return False
    return s not in extra_holidays(base)
