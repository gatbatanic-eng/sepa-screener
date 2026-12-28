"""일봉 종가 조회. 액면분할만 조정하고 배당은 조정하지 않는다."""
from __future__ import annotations

import datetime as dt
import logging
import time

import pandas as pd

from . import config
from .record import last_close

log = logging.getLogger("forecast.prices")


def clean_bars(frame: pd.DataFrame, symbol: str, last: str) -> pd.DataFrame:
    """시가·종가. 확정 전 일봉과 거래정지일은 뺀다."""
    close = pd.to_numeric(frame["Close"], errors="coerce")
    ok = close > 0
    if not symbol.startswith("^"):
        ok &= frame["Volume"] > 0                       # 거래정지일. 지수는 거래량이 빠지는 날이 있어 제외하지 않는다.
    s = pd.DataFrame({"Open": pd.to_numeric(frame["Open"], errors="coerce") if "Open" in frame else float("nan"), "Close": close})[ok]
    s.index = [pd.Timestamp(d).date().isoformat() for d in s.index]
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s[s.index <= last]


def clean(frame: pd.DataFrame, symbol: str, last: str) -> pd.Series:
    return clean_bars(frame, symbol, last)["Close"]


def fetch(symbols: dict[str, str], now: dt.datetime) -> dict[str, pd.Series]:
    """{종목: 시장}을 받아 {종목: 종가(날짜 문자열 인덱스)}를 돌려준다. 실패한 종목은 빠진다."""
    return {k: b["Close"] for k, b in fetch_bars({s: last_close(m, now) for s, m in symbols.items()}).items()}


def fetch_bars(symbols: dict[str, str]) -> dict[str, pd.DataFrame]:
    """{종목: 마지막 확정일}을 받아 {종목: 시가·종가}를 돌려준다. 실패한 종목은 빠진다."""
    import yfinance as yf

    out: dict[str, pd.DataFrame] = {}
    for symbol, last in symbols.items():
        for attempt in range(3):
            try:
                frame = yf.download(symbol, start=config.START, interval="1d", auto_adjust=False, progress=False, threads=False)
                if isinstance(frame.columns, pd.MultiIndex):
                    frame.columns = frame.columns.get_level_values(0)
                s = clean_bars(frame, symbol, last) if len(frame) else frame
                if len(s):
                    out[symbol] = s
                    break
            except Exception as exc:  # noqa: BLE001  한 종목 실패가 나머지를 막지 않게 한다
                log.warning("%s 조회 실패 (%d/3): %s", symbol, attempt + 1, exc)
            time.sleep(3 * (attempt + 1))
    return out
