"""일봉 종가 조회. 액면분할만 조정하고 배당은 조정하지 않는다."""
from __future__ import annotations

import datetime as dt
import logging
import time

import pandas as pd

from . import config
from .record import last_close

log = logging.getLogger("forecast.prices")


def clean(frame: pd.DataFrame, symbol: str, last: str) -> pd.Series:
    close = pd.to_numeric(frame["Close"], errors="coerce")
    ok = close > 0
    if not symbol.startswith("^"):
        ok &= frame["Volume"] > 0                       # 거래정지일. 지수는 거래량이 빠지는 날이 있어 제외하지 않는다.
    s = close[ok]
    s.index = [pd.Timestamp(d).date().isoformat() for d in s.index]
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s[s.index <= last]                           # 확정 전 일봉은 쓰지 않는다


def fetch(symbols: dict[str, str], now: dt.datetime) -> dict[str, pd.Series]:
    """{종목: 시장}을 받아 {종목: 종가(날짜 문자열 인덱스)}를 돌려준다. 실패한 종목은 빠진다."""
    import yfinance as yf

    out: dict[str, pd.Series] = {}
    for symbol, market in symbols.items():
        for attempt in range(3):
            try:
                frame = yf.download(symbol, start=config.START, interval="1d", auto_adjust=False, progress=False, threads=False)
                if isinstance(frame.columns, pd.MultiIndex):
                    frame.columns = frame.columns.get_level_values(0)
                s = clean(frame, symbol, last_close(market, now)) if len(frame) else pd.Series(dtype=float)
                if len(s):
                    out[symbol] = s
                    break
            except Exception as exc:  # noqa: BLE001  한 종목 실패가 나머지를 막지 않게 한다
                log.warning("%s 조회 실패 (%d/3): %s", symbol, attempt + 1, exc)
            time.sleep(3 * (attempt + 1))
    return out
