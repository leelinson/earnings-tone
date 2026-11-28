"""Out-of-sample check: do the study's tone results hold on calls it never saw?

Usage: python out_of_sample.py FEED_STATE_DIR OUT.json

The study and the FinBERT robustness check used calls up to May 2025. The live feed has
since scored newer calls (Alpha Vantage transcripts) for the 100 largest S&P 500 companies.
This reruns the same tests on those newer calls only: same features, same specification
(sector x quarter fixed effects, firm-clustered errors, measures standardized within
quarter, controls for the EPS surprise and the month-before return), effects in bps per 1 SD.

Two samples:
  all      every company in the feed (all sectors; the study was tech and comm services)
  study    only companies that were in the study's sample
SUE is (reported EPS - consensus EPS) / share price the day before the call, as in the study.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from earnings_tone import prices, study
from earnings_tone.features import zscore_within

STATE, OUT = sys.argv[1:3]
STUDY_END = pd.Timestamp("2025-05-31")  # last call date in the study sample
PANEL = "/mnt/project-files/data/processed/panel.parquet"

# GICS sectors (2023 structure: V and MA in Financials, UBER in Industrials).
SECTORS = {
    "Information Technology": "AAPL ADI AMAT AMD ANET AVGO CRWD CSCO DELL IBM INTC LRCX MSFT MU NVDA ORCL PANW PLTR QCOM TXN",
    "Communication Services": "GOOGL META NFLX DIS",
    "Consumer Discretionary": "ABNB AMZN BKNG HD LOW MCD TJX TSLA",
    "Financials": "AXP BAC GS JPM MA MS V WFC",
    "Energy": "COP CVX XOM",
    "Industrials": "CAT DE ETN GE PH RTX UBER",
    "Health Care": "ABBV AMGN GILD JNJ LLY MCK MDT MRK PFE TMO UNH VRTX",
    "Consumer Staples": "COST KO PEP PG PM WMT",
    "Materials": "LIN",
}
SECTOR = {t: s for s, ts in SECTORS.items() for t in ts.split()}

c = pd.read_parquet(Path(STATE) / "calls.parquet")
c["call_date"] = pd.to_datetime(c["call_date"])
new = c[(c["source"] == "alphavantage") & (c["call_date"] > STUDY_END)].copy()
missing = sorted(set(new["ticker"]) - set(SECTOR))
assert not missing, f"add sectors for {missing}"
new["sector"] = new["ticker"].map(SECTOR)
new["quarter"] = pd.PeriodIndex(new["call_date"], freq="Q").astype(str)
new["fe"] = new["sector"] + "_" + new["quarter"]

# SUE: EPS surprise scaled by the price the trading day before day 0.
px = prices.fetch_prices_yahoo(sorted(new["ticker"].unique()), start=str((new["call_date"].min() - pd.Timedelta(days=30)).date()))
def price_before(r):
    s = px[r.ticker].dropna() if r.ticker in px else pd.Series(dtype=float)
    s = s[s.index < r.call_date]
    return s.iloc[-1] if len(s) else np.nan
new["price_before"] = [price_before(r) for r in new.itertuples()]
new["sue"] = (new["reported_eps"] - new["estimated_eps"]) / new["price_before"]
lo, hi = new["sue"].quantile([0.01, 0.99])
new["sue"] = new["sue"].clip(lo, hi)

cols = ["fb_tone_gap", "fb_qa_net", "fb_qa_neg_share", "fb_q_net", "qa_net_tone", "tone_gap", "qa_hedging", "sue"]
new = zscore_within(new, cols)
study_firms = set(pd.read_parquet(PANEL, columns=["ticker"])["ticker"])
CTRL = " + z_sue + pre_ret_m20_m1"

# In-sample estimates to compare against (study, after the event-date fix, and FinBERT check).
IN_SAMPLE = {
    ("car_2_20", "z_fb_tone_gap"): (-48.0, -2.72),
    ("car_0_1", "z_fb_qa_net"): (22.0, 1.26),
    ("car_0_1", "z_qa_net_tone"): (45.0, 2.15),
    ("car_2_20", "z_tone_gap"): (-13.9, -0.91),
    ("car_0_1", "z_qa_hedging"): (-26.3, -1.50),
    ("car_0_1", "z_fb_qa_neg_share"): (-96.0, -4.04),
    ("car_0_1", "z_fb_q_net"): (164.0, 8.26),
}
TESTS = [
    ("FinBERT tone gap, drift days +2 to +20", "car_2_20", "z_fb_tone_gap"),
    ("Dictionary Q&A net tone, days 0 to +1", "car_0_1", "z_qa_net_tone"),
    ("FinBERT tone in answers, days 0 to +1", "car_0_1", "z_fb_qa_net"),
    ("Dictionary tone gap, drift (H3)", "car_2_20", "z_tone_gap"),
    ("Dictionary hedging in answers (H1)", "car_0_1", "z_qa_hedging"),
    ("FinBERT negative answer share, days 0 to +1", "car_0_1", "z_fb_qa_neg_share"),
    ("FinBERT analyst question tone, days 0 to +1", "car_0_1", "z_fb_q_net"),
]


def fit(df, y, v, fe=True):
    r = study.run_spec(df, f"{y} ~ {v}{CTRL}", fe=fe)
    b, se = float(1e4 * r.params[v]), float(1e4 * r.bse[v])
    return {"coef_bps": round(b, 1), "se_bps": round(se, 1), "t_stat": round(float(r.tvalues[v]), 2),
            "ci95_bps": [round(b - 1.96 * se, 1), round(b + 1.96 * se, 1)], "n": int(r.nobs),
            "firms": int(df.dropna(subset=[y, v, "z_sue", "pre_ret_m20_m1"])["ticker"].nunique())}


rows = []
for label, y, v in TESTS:
    ins_b, ins_t = IN_SAMPLE[(y, v)]
    for name, df, fe in (("all", new, True), ("all, quarter FE only", new.assign(fe=new["quarter"]), True),
                         ("study firms", new[new["ticker"].isin(study_firms)], True)):
        r = fit(df, y, v, fe)
        # Does the new estimate differ from the in-sample one? (ignores in-sample error, so generous)
        r.update({"test": label, "sample": name, "in_sample_bps": ins_b, "in_sample_t": ins_t,
                  "same_sign": bool(np.sign(r["coef_bps"]) == np.sign(ins_b)),
                  "in_sample_inside_ci": bool(r["ci95_bps"][0] <= ins_b <= r["ci95_bps"][1])})
        rows.append(r)

out = {
    "sample": {"calls": int(len(new)), "with_car_2_20": int(new["car_2_20"].notna().sum()),
               "with_sue": int(new["sue"].notna().sum()), "firms": int(new["ticker"].nunique()),
               "study_firms": int(new["ticker"].isin(study_firms).sum()),
               "first_call": str(new["call_date"].min().date()), "last_call": str(new["call_date"].max().date()),
               "quarters": sorted(new["quarter"].unique())},
    "rows": rows,
}
json.dump(out, open(OUT, "w"), indent=1)
print(json.dumps(out["sample"]))
for r in rows:
    print(f"{r['test']:<46} {r['sample']:<22} {r['coef_bps']:>7} bps  t={r['t_stat']:>5}  "
          f"CI {r['ci95_bps']}  n={r['n']:>3}  firms={r['firms']:>2}  (in-sample {r['in_sample_bps']}, t {r['in_sample_t']})")
