import json
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd
import pytest

from earnings_tone import alphavantage as av, feed, universe
from test_nlp import fake_scorer

TODAY = pd.Timestamp("2025-08-01")

ENTRIES = [
    {"speaker": "Operator", "title": "Operator", "content": "Welcome to the earnings call.", "sentiment": "0.1"},
    {"speaker": "Jane Doe", "title": "Chief Executive Officer", "content": "Revenue grew strongly this quarter. Margins grew in every region.", "sentiment": "0.8"},
    {"speaker": "John Roe", "title": "Chief Financial Officer", "content": "Cash flow grew to a record level for the year.", "sentiment": "0.7"},
    {"speaker": "Operator", "title": "Operator", "content": "We will now begin the question-and-answer session. Our first question comes from Sam Lee with Big Bank.", "sentiment": "0.0"},
    {"speaker": "Sam Lee", "title": "Analyst", "content": "Why did sales in China slow down this quarter?", "sentiment": "-0.2"},
    {"speaker": "Jane Doe", "title": "Chief Executive Officer", "content": "China sales declined on weaker demand. We expect the region to stay about the same.", "sentiment": "-0.3"},
    {"speaker": "Operator", "title": "Operator", "content": "Our next question comes from Ann Kim with Other Bank.", "sentiment": "0.0"},
    {"speaker": "Ann Kim", "title": "Analyst", "content": "How should we think about margins for next year?", "sentiment": "0.0"},
    {"speaker": "John Roe", "title": "Chief Financial Officer", "content": "Margins grew this year and we see that holding next year too.", "sentiment": "0.5"},
]


def earnings_json(sym):
    return {"symbol": sym, "annualEarnings": [{"fiscalDateEnding": "2024-12-31"}],
            "quarterlyEarnings": [
                {"fiscalDateEnding": "2025-06-30", "reportedDate": "2025-07-29", "reportedEPS": "1.1",
                 "estimatedEPS": "1.0", "surprisePercentage": "10", "reportTime": "post-market"},
                {"fiscalDateEnding": "2025-03-31", "reportedDate": "2025-04-29", "reportedEPS": "0.9",
                 "estimatedEPS": "1.0", "surprisePercentage": "-10", "reportTime": "pre-market"},
                {"fiscalDateEnding": "2024-12-31", "reportedDate": "2025-01-28", "reportedEPS": "1.0",
                 "estimatedEPS": "1.0", "surprisePercentage": "0", "reportTime": "post-market"}]}


class FakeAV:
    """Serves EARNINGS for any symbol and transcripts except the ones listed as missing."""
    def __init__(self, missing=(), limit_after=None):
        self.calls, self.missing, self.limit_after = [], set(missing), limit_after

    def __call__(self, url):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        self.calls.append((q["function"], q["symbol"], q.get("quarter")))
        if self.limit_after is not None and len(self.calls) > self.limit_after:
            return json.dumps({"Information": "Our standard API rate limit is 25 requests per day."})
        if q["function"] == "EARNINGS":
            return json.dumps(earnings_json(q["symbol"]))
        if (q["symbol"], q["quarter"]) in self.missing:
            return json.dumps({"symbol": q["symbol"], "quarter": q["quarter"], "transcript": []})
        return json.dumps({"symbol": q["symbol"], "quarter": q["quarter"], "transcript": ENTRIES})


def uni(tickers=("AAA", "BBB")):
    return pd.DataFrame({"rank": range(1, len(tickers) + 1), "ticker": list(tickers), "name": [t + " Inc" for t in tickers],
                         "market_cap": [1e12 / (i + 1) for i in range(len(tickers))],
                         "earnings_at": [pd.Timestamp("2025-07-29 16:05")] + [pd.Timestamp("2025-10-28")] * (len(tickers) - 1),
                         "earnings_call_at": [None] * len(tickers), "earnings_date_estimate": [False] * len(tickers)})


LEX = {"positive": {"grew", "record", "strongly"}, "negative": {"declined", "weaker"},
       "uncertainty": {"expect"}, "weak_modal": set()}


@pytest.mark.parametrize("end,fy,label", [
    ("2025-07-27", 1, "2026Q2"),   # NVDA, fiscal year ends late January
    ("2024-12-28", 9, "2025Q1"),   # AAPL, fiscal year ends late September
    ("2025-09-30", 6, "2026Q1"),   # MSFT, June year end
    ("2025-09-30", 12, "2025Q3"),  # calendar year
    ("2025-01-04", 9, "2025Q1"),   # 53-week quarter ending in the first days of a month
])
def test_fiscal_quarter(end, fy, label):
    assert av.fiscal_quarter(pd.Timestamp(end), fy) == label


NVDA_EARNINGS = {"symbol": "NVDA",
                 # Alpha Vantage's annual rows: the newest is a partial year, and the probe showed
                 # they don't give NVDA's January year end, so labels must not come from them.
                 "annualEarnings": [{"fiscalDateEnding": "2026-07-31"}, {"fiscalDateEnding": "2025-12-31"}],
                 "quarterlyEarnings": [
                     {"fiscalDateEnding": "2026-07-31", "reportedDate": "2026-08-26", "reportedEPS": "2.22",
                      "estimatedEPS": "2.09", "surprisePercentage": "6.2", "reportTime": "post-market"},
                     {"fiscalDateEnding": "2026-04-30", "reportedDate": "2026-05-20", "reportedEPS": "1.87",
                      "estimatedEPS": "1.77", "surprisePercentage": "5.6", "reportTime": "post-market"},
                     {"fiscalDateEnding": "2025-04-30", "reportedDate": "2025-05-28", "reportedEPS": "0.81",
                      "estimatedEPS": "0.73", "surprisePercentage": "11", "reportTime": "post-market"},
                     {"fiscalDateEnding": "2025-01-31", "reportedDate": "2025-02-26", "reportedEPS": "0.89",
                      "estimatedEPS": "0.85", "surprisePercentage": "4.7", "reportTime": "post-market"}]}


def test_parse_earnings_counts_quarters_from_the_anchor():
    # Missing quarters in between are fine as long as AV lists every period end it has;
    # here it skips none between the anchor (FY2025 Q4, reported 2025-02-26) and 2025-05-28.
    full = dict(NVDA_EARNINGS)
    full["quarterlyEarnings"] = NVDA_EARNINGS["quarterlyEarnings"][:2] + [
        {"fiscalDateEnding": "2026-01-31", "reportedDate": "2026-02-25"},
        {"fiscalDateEnding": "2025-10-31", "reportedDate": "2025-11-19"},
        {"fiscalDateEnding": "2025-07-31", "reportedDate": "2025-08-27"},
    ] + NVDA_EARNINGS["quarterlyEarnings"][2:]
    e = av.parse_earnings(full, anchor=(pd.Timestamp("2025-02-26"), "2025Q4"))
    assert e["fiscal_quarter"].tolist() == ["2025Q4", "2026Q1", "2026Q2", "2026Q3", "2026Q4", "2027Q1", "2027Q2"]
    assert (e["label_source"] == "anchor").all() and e.iloc[-1]["surprise_pct"] == 6.2


def test_parse_earnings_without_anchor_falls_back_and_says_so():
    e = av.parse_earnings({"symbol": "x", "annualEarnings": [{"fiscalDateEnding": "2025-06-30"},
                                                              {"fiscalDateEnding": "2024-12-31"},
                                                              {"fiscalDateEnding": "2023-12-31"}],
                           "quarterlyEarnings": [{"fiscalDateEnding": "2025-06-30", "reportedDate": "2025-07-29"}]})
    assert e.loc[0, "fiscal_quarter"] == "2025Q2" and e.loc[0, "label_source"] == "fy_month_guess"


def test_anchors_file_covers_the_big_names():
    a = av.load_anchors()
    assert a["NVDA"] == (pd.Timestamp("2025-02-26"), "2025Q4") and a["AAPL"][1] == "2025Q2"


@pytest.mark.parametrize("text,label,ok", [
    ("Welcome to NVIDIA's conference call for the third quarter of fiscal 2026.", "2026Q3", True),
    ("Welcome to NVIDIA's conference call for the third quarter of fiscal 2026.", "2026Q2", False),
    ("Good morning and welcome to the Q4 FY25 earnings call.", "2025Q4", True),
    ("Welcome to the first quarter 2025 earnings conference call.", "2024Q1", False),
    ("Thank you for standing by.", "2025Q1", True),
])
def test_label_agrees_with_transcript_opening(text, label, ok):
    assert av.label_agrees(label, [{"content": text}]) is ok


class Serves(FakeAV):
    """FakeAV whose transcripts are replaced by `entries` (or by nothing)."""
    def __init__(self, entries, **kw):
        super().__init__(**kw)
        self.entries = entries

    def __call__(self, url):
        out = json.loads(super().__call__(url))
        if "transcript" in out:
            out["transcript"] = self.entries
        return json.dumps(out)


def test_mismatched_transcript_is_never_stored_and_is_retried():
    wrong = [dict(ENTRIES[0], content="Welcome to the fourth quarter fiscal 2025 call.")] + ENTRIES[1:]
    state = feed.State()
    run = lambda opener, day: feed.update(state, uni(["AAA"]), av.Client("k", budget=2, min_interval=0, opener=opener),
                                          fake_scorer, LEX, today=TODAY + pd.Timedelta(days=day),
                                          log=lambda *_: None, anchors={})
    stats = run(Serves(wrong), 0)
    assert stats["label_mismatch"] == 1 and state.calls.empty
    assert state.attempts["AAA|2025Q2"]["tries"] == 1
    assert state.attempts["AAA|2025Q2"]["status"].startswith("label_mismatch")
    # Once the right call is posted, the retry scores it.
    run(FakeAV(), 2)
    assert "2025Q2" in set(state.calls["fiscal_quarter"]) and "AAA|2025Q2" not in state.attempts


def test_old_final_mismatches_get_another_try(tmp_path):
    feed.State(attempts={"AAA|2025Q2": {"tries": feed.MAX_TRIES, "last": "2025-07-30", "status": "label_mismatch: says (4, None)"},
                         "BBB|2025Q2": {"tries": feed.MAX_TRIES, "last": "2025-07-30"}}).save(tmp_path)
    att = feed.State.load(tmp_path).attempts
    assert att["AAA|2025Q2"]["tries"] == feed.MAX_TRIES - 1 and att["BBB|2025Q2"]["tries"] == feed.MAX_TRIES


def test_transcript_without_qa_is_not_retried():
    prepared_only = ENTRIES[:3]
    state = feed.State()
    stats = feed.update(state, uni(["AAA"]), av.Client("k", budget=2, min_interval=0, opener=Serves(prepared_only)),
                        fake_scorer, LEX, today=TODAY, log=lambda *_: None, anchors={})
    assert stats["no_qa"] == 1 and state.attempts["AAA|2025Q2"]["tries"] == feed.MAX_TRIES


def test_retry_waits_double():
    assert [feed.retry_wait(n).days for n in (1, 2, 3)] == [2, 4, 8]
    state = feed.State()
    fake = FakeAV(missing={("AAA", "2025Q2")})
    for day in range(0, 15):
        feed.update(state, uni(["AAA"]), av.Client("k", budget=25, min_interval=0, opener=fake), fake_scorer, LEX,
                    today=TODAY + pd.Timedelta(days=day), log=lambda *_: None, anchors={})
    tries = [c for c in fake.calls if c == ("EARNINGS_CALL_TRANSCRIPT", "AAA", "2025Q2")]
    assert len(tries) == feed.MAX_TRIES  # days 0, 2, 6 and 14


def test_network_errors_are_retried_then_stop_without_losing_scores():
    class Flaky(FakeAV):
        def __init__(self, fail_on):
            super().__init__()
            self.fail_on, self.n = fail_on, 0

        def __call__(self, url):
            self.n += 1
            if self.n in self.fail_on:
                raise OSError("Connection reset by peer")
            return super().__call__(url)

    # One dropped connection is retried transparently.
    state = feed.State()
    stats = feed.update(state, uni(["AAA"]), av.Client("k", budget=4, min_interval=0, backoff=0, opener=Flaky({2})),
                        fake_scorer, LEX, today=TODAY, log=lambda *_: None, anchors={})
    assert stats["scored"] == 3 and "error" not in stats
    # A request that keeps failing stops the run, but earlier scores are kept.
    state = feed.State()
    stats = feed.update(state, uni(["AAA"]), av.Client("k", budget=4, min_interval=0, backoff=0,
                                                       opener=Flaky({3, 4, 5})),
                        fake_scorer, LEX, today=TODAY, log=lambda *_: None, anchors={})
    assert stats["scored"] == 1 and len(state.calls) == 1 and "Connection reset" in stats["error"]


def test_to_transcript_labels_sections_and_roles():
    t = av.to_transcript("AAA", pd.Timestamp("2025-07-29"), True, ENTRIES)
    assert len(t.qa_pairs()) == 2
    assert {x.role for x in t.turns if x.speaker == "Sam Lee"} == {"analyst"}
    assert np.isclose(t.meta["av_sentiment"], np.mean([float(e["sentiment"]) for e in ENTRIES]))


def test_rank_universe_filters_members_and_share_classes():
    q = [{"symbol": s, "marketCap": m, "displayName": s, "earningsTimestamp": 1753819200}
         for s, m in [("NVDA", 5e12), ("TSM", 2e12), ("GOOGL", 3e12), ("GOOG", 3e12), ("BRK-B", 1e12), ("BF-B", 1e10)]]
    u = universe.rank_universe(q, {"NVDA", "GOOGL", "GOOG", "BF.B"}, n=10)
    assert u["ticker"].tolist() == ["NVDA", "GOOGL", "BF.B"] and u["rank"].tolist() == [1, 2, 3]
    assert u.loc[0, "earnings_at"] == pd.Timestamp("2025-07-29 16:00")


def test_update_scores_new_and_backfill_and_respects_budget():
    fake = FakeAV(missing={("BBB", "2025Q2")})
    state = feed.State()
    client = av.Client("k", budget=8, min_interval=0, opener=fake)
    stats = feed.update(state, uni(), client, fake_scorer, LEX, today=TODAY, log=lambda *_: None)
    # AAA reported 3 days ago so goes first. Every company's newest quarter comes before backfill.
    T = "EARNINGS_CALL_TRANSCRIPT"
    assert fake.calls == [("EARNINGS", "AAA", None), (T, "AAA", "2025Q2"), ("EARNINGS", "BBB", None), (T, "BBB", "2025Q2"),
                          (T, "AAA", "2025Q1"), (T, "AAA", "2024Q4"), (T, "BBB", "2025Q1"), (T, "BBB", "2024Q4")]
    assert stats["requests_used"] == 8 and stats["scored"] == 5 and stats["transcripts_empty"] == 1
    assert state.attempts["BBB|2025Q2"]["tries"] == 1
    row = state.calls.iloc[0]
    assert row["fiscal_quarter"] == "2025Q2" and row["surprise_pct"] == 10 and bool(row["call_after_close"])
    assert row["fb_prep_net"] > 0 and "declined" in json.loads(row["excerpts"])["negative"][0]["text"]
    assert not bool(state.calls.set_index("fiscal_quarter").loc["2025Q1"].iloc[0]["call_after_close"])

    # Next day: nothing new to fetch for AAA; BBB's missing quarter waits RETRY_DAYS.
    fake2 = FakeAV()
    stats2 = feed.update(state, uni(), av.Client("k", budget=25, min_interval=0, opener=fake2), fake_scorer, LEX,
                         today=TODAY + pd.Timedelta(days=1), log=lambda *_: None)
    assert stats2["requests_used"] == 0
    stats3 = feed.update(state, uni(), av.Client("k", budget=25, min_interval=0, opener=fake2), fake_scorer, LEX,
                         today=TODAY + pd.Timedelta(days=3), log=lambda *_: None)
    assert fake2.calls == [("EARNINGS_CALL_TRANSCRIPT", "BBB", "2025Q2")] and stats3["scored"] == 1
    assert "BBB|2025Q2" not in state.attempts


def test_rate_limit_message_stops_cleanly():
    state = feed.State()
    stats = feed.update(state, uni(), av.Client("k", budget=25, min_interval=0, opener=FakeAV(limit_after=2)),
                        fake_scorer, LEX, today=TODAY, log=lambda *_: None)
    assert stats["scored"] == 1 and stats["requests_used"] == 3


def test_state_round_trip_history_and_export(tmp_path):
    state = feed.State()
    feed.update(state, uni(["AAA"]), av.Client("k", budget=4, min_interval=0, opener=FakeAV()), fake_scorer, LEX,
                today=TODAY, log=lambda *_: None)
    hist = state.calls.copy()
    hist["call_date"] = [pd.Timestamp("2024-01-30") - pd.DateOffset(months=3 * i) for i in range(len(hist))]
    hist["qa_net_tone"] = [1.0, 2.0, 3.0]
    more = hist.copy(); more["call_date"] = more["call_date"] - pd.DateOffset(years=1)
    feed.add_history(state, pd.concat([hist, more]).drop(columns=["source"]))
    feed.add_history(state, hist.drop(columns=["source"]))  # duplicates are skipped
    assert len(state.calls) == 9 and (state.calls["source"] == "huggingface").sum() == 6
    state.save(tmp_path / "s")
    again = feed.State.load(tmp_path / "s")
    assert len(again.calls) == 9 and again.attempts == state.attempts
    p = feed.export_site(again, uni(["AAA"]), tmp_path / "site", today=TODAY)
    d = json.loads(p.read_text())
    assert len(d["calls"]) == 3 and d["calls"][0]["call_date"] == "2025-07-29"
    assert d["calls"][0]["own_z_qa_net_tone"] is not None and d["calls"][0]["name"] == "AAA Inc"
    assert d["calls"][0]["excerpts"]["positive"] and d["upcoming"] == []
