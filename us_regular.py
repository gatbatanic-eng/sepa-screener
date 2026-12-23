"""US daily outage recovery. No forward fills, estimates or intraday candles."""
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import math
import re
from threading import Lock
from urllib.request import Request, urlopen

import pandas as pd

# Weekday closures in the Trend US session calendar, 2026-27.
CLOSED = set("2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25 2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24".split())
_lock = Lock()
_symbols = None
OHLCV = ["Open", "High", "Low", "Close", "Volume"]


def request(path):
    with urlopen(Request("https://api.stock.naver.com/" + path,
                         headers={"User-Agent": "GoldenCode-Collection/1.0"}), timeout=12) as r:
        return json.load(r)


def page(pair):
    market, number = pair
    try:
        rows = request(f"stock/exchange/{market}/marketValue?page={number}&pageSize=100")["stocks"]
        return [(row["symbolCode"].replace(".", "-").replace(" ", "-"), row["reutersCode"]) for row in rows
                if row.get("nationType") == "USA" and (row.get("currencyType") or {}).get("code") == "USD"
                and (row.get("stockExchangeType") or {}).get("name") == market
                and row.get("symbolCode") and re.fullmatch(r"[A-Za-z0-9.\-]+", row.get("reutersCode") or "")]
    except Exception as exc:
        logging.warning("US symbol list %s %s unavailable: %s", market, number, type(exc).__name__)
        return []


def route(code):
    global _symbols
    if code == "US500":
        return "index/.INX"
    with _lock:
        if _symbols is None:
            symbols = {}
            with ThreadPoolExecutor(max_workers=4) as workers:
                for pairs in workers.map(page, [(m, i) for i in range(1, 16) for m in ("NASDAQ", "NYSE")]):
                    for ticker, ric in pairs:
                        symbols.setdefault(ticker, set()).add(ric)
            _symbols = symbols
    choices = _symbols.get(code, set())
    return "item/" + next(iter(choices)) if len(choices) == 1 else None


def fill(code, frame, cutoff):
    if frame.empty:
        return frame
    try:
        base = frame.copy()
        base.index = pd.to_datetime(base.index).tz_localize(None).normalize()
        base = base.loc[base.index <= cutoff].sort_index()
        start = max(base.index.min(), cutoff - pd.Timedelta(days=100))
        sessions = [d for d in pd.bdate_range(start, cutoff) if d.date().isoformat() not in CLOSED]
        missing = [d for d in sessions if d not in base.index or pd.isna(base.loc[d, "Close"])]
        if not missing:
            return base
        path = route(code)
        if not path:
            return base
        begin = missing[0] - pd.Timedelta(days=10)
        rows = request(f"chart/foreign/{path}/day?startDateTime={begin:%Y%m%d}&endDateTime={cutoff:%Y%m%d}")
        quotes = {}
        for row in rows:
            day = pd.Timestamp(row["localDate"])
            if day > cutoff or day < begin:
                continue
            if day in quotes:
                raise ValueError("duplicate daily candle")
            quotes[day] = row
        anchor = base.loc[base.index < missing[0], "Close"].dropna().tail(2)
        if len(anchor) < 2 or not all(abs(float(quotes[d]["closePrice"]) / v - 1) <= .001
                                    for d, v in anchor.items() if v > 0) or not (anchor > 0).all():
            return base
        for d in missing:
            if d not in quotes:
                continue
            row = quotes[d]
            values = [row.get(k) for k in ("openPrice", "highPrice", "lowPrice", "closePrice", "accumulatedTradingVolume")]
            if not all(type(v) in (float, int) and math.isfinite(v) and v > 0 for v in values):
                continue
            o, h, low, c, vol = values
            if low <= min(o, c) <= max(o, c) <= h:
                base.loc[d, OHLCV] = values
        base = base.sort_index()
        if "Change" in base:
            base["Change"] = base.Close.pct_change(fill_method=None)
        return base
    except Exception as exc:
        logging.warning("[%s] US daily patch rejected: %s", code, type(exc).__name__)
        return frame
