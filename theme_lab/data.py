"""테마 연구 공용 데이터: 테마 분류표와 일봉(Yahoo 수정주가). Yahoo는 GitHub Actions에서만 열린다. 가격 원자료는 저장소에 커밋하지 않는다."""
from __future__ import annotations

import csv
import os
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
MAP_CSV = ROOT / "data" / "theme_map.csv"
EXTRA_CSV = ROOT / "data" / "theme_map_extra.csv"
OUT = ROOT / "research" / "theme_lab"
INDEX = {"kr": "^KS11", "us": "^GSPC"}
FETCH_START = os.environ.get("TL_FETCH_START") or "2020-07-01"


def load_map(path: Path = MAP_CSV) -> pd.DataFrame:
    with open(path, encoding="utf-8", newline="") as fh:
        df = pd.DataFrame(list(csv.DictReader(fh)))
    if df.duplicated(["market", "code"]).any():
        raise ValueError("테마 분류표에 같은 종목이 두 번 있음")
    if (df["theme"] == "").any():
        raise ValueError("테마가 빈 종목이 있음")
    return df


def load_map_all() -> pd.DataFrame:
    """분류표 + 자주 들어오는 한국 종목 추가분. 매일 쓰는 요약용이다. 5년 검증은 고정된 분류표(load_map)만 쓴다."""
    df = pd.concat([load_map(), load_map(EXTRA_CSV)], ignore_index=True)
    if df.duplicated(["market", "code"]).any():
        raise ValueError("추가 분류표가 원래 분류표와 겹침")
    return df


def yahoo_symbol(market: str, code: str, exchange: str) -> str:
    return code.replace(".", "-") if market == "us" else code + (".KQ" if exchange == "KOSDAQ" else ".KS")


def load_prices(market: str, tm: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.Series]:
    """(종가, 거래대금, 지수 종가). 열은 종목코드, 행은 지수 거래일."""
    import yfinance as yf

    from leader_backtest.main import fetch_ohlcv
    sub = tm[tm["market"] == market]
    sym = {yahoo_symbol(market, r.code, r.exchange): r.code for r in sub.itertuples()}
    raw = fetch_ohlcv(list(sym), start=FETCH_START)
    f = yf.download(INDEX[market], start=FETCH_START, interval="1d", auto_adjust=True, progress=False)
    idx = f["Close"].iloc[:, 0] if isinstance(f.columns, pd.MultiIndex) else f["Close"]
    idx.index = pd.DatetimeIndex(idx.index).tz_localize(None)
    idx = idx.dropna()
    close = pd.DataFrame({sym[s]: d["close"] for s, d in raw.items()}).reindex(idx.index)
    tv = pd.DataFrame({sym[s]: d["close"] * d["volume"] for s, d in raw.items()}).reindex(idx.index)
    return close, tv, idx


def daily_returns(close: pd.DataFrame, market: str) -> pd.DataFrame:
    """일간 수익률. 한국은 가격제한폭(30%)을 넘는 값, 미국은 60%를 넘는 값을 자료 오류로 보고 결측 처리한다."""
    r = close.pct_change(fill_method=None)
    return r.where(r.abs() <= (0.31 if market == "kr" else 0.60))
