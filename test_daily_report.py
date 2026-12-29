# -*- coding: utf-8 -*-
"""2026-12-28 daily_report:多段 part 串接、finishReason 檢查、429/500/503 重試、失敗保留上一份"""
import json

import daily_report as R

LONG = "今日題材觀察。" * 60          # > 300 字


class Resp:
    def __init__(self, code, data=None, text=""):
        self.status_code, self._d, self.text = code, data, text

    def json(self):
        return self._d


def ok(parts, finish="STOP"):
    return Resp(200, {"candidates": [{"content": {"parts": parts}, "finishReason": finish}], "usageMetadata": {"t": 1}})


def seq(*rs):
    rs = list(rs)
    calls = []

    def post(*a, **k):
        calls.append(1)
        return rs.pop(0)
    post.calls = calls
    return post


def test_two_parts_concatenated_and_thought_skipped(monkeypatch):
    monkeypatch.setattr(R, "GEMINI_KEY", "dummy")
    p = seq(ok([{"text": "思考過程", "thought": True}, {"text": LONG[:200]}, {"text": LONG[200:]}]))
    text, meta = R.call_gemini("x", "2026年12月28日", p, lambda s: None)
    assert text == LONG and "思考過程" not in text


def test_max_tokens_is_failure(monkeypatch):
    monkeypatch.setattr(R, "GEMINI_KEY", "dummy")
    text, err = R.call_gemini("x", "d", seq(ok([{"text": LONG}], "MAX_TOKENS")), lambda s: None)
    assert text is None and "MAX_TOKENS" in err
    text, err = R.call_gemini("x", "d", seq(ok([{"text": "太短"}])), lambda s: None)
    assert text is None and "少於 300" in err


def test_503_then_200_retries(monkeypatch):
    monkeypatch.setattr(R, "GEMINI_KEY", "dummy")
    waits = []
    p = seq(Resp(503, text="overloaded"), Resp(429, text="quota"), ok([{"text": LONG}]))
    text, meta = R.call_gemini("x", "d", p, waits.append)
    assert text == LONG and waits == [10, 30] and len(p.calls) == 3


def test_retry_gives_up_after_three_retries(monkeypatch):
    monkeypatch.setattr(R, "GEMINI_KEY", "dummy")
    p = seq(*[Resp(500, text="err")] * 4)
    text, err = R.call_gemini("x", "d", p, lambda s: None)
    assert text is None and err.startswith("HTTP 500") and len(p.calls) == 4


def test_main_failure_keeps_previous_report(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(R, "GEMINI_KEY", "dummy")
    json.dump({"date": "20261227", "date_str": "2026年12月27日", "report": "昨天的完整報告"},
              open(R.OUT_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({"date": "20261228", "summary": {}}, open(R.DIGEST_FILE, "w", encoding="utf-8"))
    monkeypatch.setattr(R, "format_digest_for_prompt", lambda d, t: "x")
    R.main(post=seq(ok([{"text": LONG}], "MAX_TOKENS")), sleep=lambda s: None)
    d = json.load(open(R.DIGEST_FILE, encoding="utf-8"))
    assert d["daily_report"] == "昨天的完整報告" and d["daily_report_date"] == "2026年12月27日"
    assert d["daily_report_stale"] is True and "MAX_TOKENS" in d["daily_report_error"]
    assert json.load(open(R.OUT_FILE, encoding="utf-8"))["report"] == "昨天的完整報告"
    # 下一次成功 → 清掉 stale
    R.main(post=seq(ok([{"text": LONG}])), sleep=lambda s: None)
    d = json.load(open(R.DIGEST_FILE, encoding="utf-8"))
    assert d["daily_report"] == LONG and "daily_report_stale" not in d and "daily_report_error" not in d
