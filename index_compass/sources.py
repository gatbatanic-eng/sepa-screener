"""수집 어댑터. 운영 경로(macro/fetch_macro.load_history)를 호출하지 않는다.

모든 함수는 (DataFrame, info) 를 돌려준다.
  DataFrame: index=Date(naive), 열 Close 필수, Open/High/Low/AdjClose/Volume 선택
  info: 출처 설명, 변환 내역, 원자료에서 버린 행 수 등

주의: FinanceDataReader 의 FRED 리더는 휴일을 앞값으로 채우므로(ffill) 쓰지 않고
FRED CSV 를 직접 받는다. 빈 값은 그대로 결측으로 둔다.
"""
from __future__ import annotations

import io
import os
import time

import pandas as pd
import requests

# Yahoo 는 브라우저형 UA 가 필요하고, FRED 는 그런 UA 를 거부한다 → 출처별로 다르게 쓴다
YAHOO_HEADERS = {"User-Agent": "Mozilla/5.0 AppleWebKit/537.36"}
COLS = ["Open", "High", "Low", "Close", "AdjClose", "Volume"]


def _get(url: str, tries: int = 3, headers: dict | None = None, **kw) -> requests.Response:
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, headers=headers or {}, timeout=90, **kw)
            r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"요청 실패 {url.split('?')[0]}: {last}")


def _std(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns={"Adj Close": "AdjClose"})
    df = df[[c for c in COLS if c in df.columns]].copy()
    df.index = pd.DatetimeIndex(pd.to_datetime(df.index)).tz_localize(None).normalize()
    df.index.name = "Date"
    return df.sort_index()


def fetch_fdr(symbol: str, start: str):
    import FinanceDataReader as fdr

    raw = fdr.DataReader(symbol, start)
    df = _std(raw)
    return df, {"desc": f"FinanceDataReader {fdr.__version__} DataReader('{symbol}')",
                "raw_columns": list(map(str, raw.columns))}


def fetch_yahoo(symbol: str, start: str):
    """Yahoo chart API 직접 호출 (배당·분할 이벤트 포함). 일봉 날짜는 거래소 현지 기준."""
    p1 = int(pd.Timestamp(start).timestamp()) - 86400
    p2 = int(pd.Timestamp.now(tz="UTC").timestamp()) + 86400
    url = (f"https://query2.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(symbol)}"
           f"?period1={p1}&period2={p2}&interval=1d&includeAdjustedClose=true&events=div%2Csplit")
    j = _get(url, headers=YAHOO_HEADERS).json()["chart"]["result"][0]
    meta = j.get("meta", {})
    tz = meta.get("exchangeTimezoneName") or "UTC"
    ts = pd.to_datetime(j.get("timestamp", []), unit="s", utc=True).tz_convert(tz).normalize().tz_localize(None)
    q = j["indicators"]["quote"][0]
    df = pd.DataFrame({"Open": q.get("open"), "High": q.get("high"), "Low": q.get("low"),
                       "Close": q.get("close"), "Volume": q.get("volume")}, index=ts)
    adj = j["indicators"].get("adjclose")
    if adj:
        df["AdjClose"] = adj[0].get("adjclose")
    n_raw = len(df)
    df = df[df.notna().any(axis=1) | ~df.index.duplicated(keep=False)]
    df = df[~df.index.duplicated(keep="last")]
    ev = j.get("events", {}) or {}
    divs = sorted((pd.to_datetime(int(v["date"]), unit="s", utc=True).tz_convert(tz).date().isoformat(), v["amount"])
                  for v in (ev.get("dividends") or {}).values())
    splits = sorted((pd.to_datetime(int(v["date"]), unit="s", utc=True).tz_convert(tz).date().isoformat(),
                     f'{v.get("numerator")}:{v.get("denominator")}')
                    for v in (ev.get("splits") or {}).values())
    return _std(df), {"desc": f"Yahoo chart API {symbol} (exchange tz {tz})",
                      "exchange_tz": tz, "dropped_duplicate_rows": n_raw - len(df),
                      "dividends": divs, "splits": splits, "currency": meta.get("currency")}


def fetch_fred(code: str, start: str):
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={code}&cosd={start}"
    raw = pd.read_csv(io.StringIO(_get(url).text))
    raw.columns = ["Date", "Close"]
    raw["Date"] = pd.to_datetime(raw["Date"])
    blank = raw["Close"].astype(str).str.strip().isin([".", "", "nan"])
    raw["Close"] = pd.to_numeric(raw["Close"], errors="coerce")
    df = raw.set_index("Date")[["Close"]]
    holiday_marks = int(blank.sum())
    df = df[~blank.values]  # FRED '.' 표시(휴일·미고시)는 행 자체가 없는 것으로 취급
    return _std(df), {"desc": f"FRED fredgraph.csv id={code}", "fred_blank_rows_removed": holiday_marks,
                      "blank_dates": [d.date().isoformat() for d in raw.loc[blank, "Date"]]}


def fetch_ecos(code: str, start: str):
    key = os.environ.get("ECOS_API_KEY")
    if not key:
        raise RuntimeError("ECOS_API_KEY 환경변수 없음")
    stat, item = code.split("/")
    rows, i = [], 1
    end = pd.Timestamp.now().strftime("%Y%m%d")
    while True:
        url = (f"https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/{i}/{i + 9999}/"
               f"{stat}/D/{pd.Timestamp(start):%Y%m%d}/{end}/{item}")
        part = _get(url).json().get("StatisticSearch", {}).get("row", [])
        rows += part
        if len(part) < 10000:
            break
        i += 10000
    if not rows:
        raise RuntimeError("ECOS 응답 비어 있음")
    d = pd.DataFrame(rows)
    df = pd.DataFrame({"Close": pd.to_numeric(d["DATA_VALUE"], errors="coerce").values},
                      index=pd.to_datetime(d["TIME"], format="%Y%m%d"))
    return _std(df), {"desc": f"한국은행 ECOS {stat}/{item}"}


FETCHERS = {"fdr": fetch_fdr, "yahoo": fetch_yahoo, "fred": fetch_fred, "ecos": fetch_ecos}


def fetch(src: str, symbol: str, start: str):
    return FETCHERS[src](symbol, start)


def fix_unit_break(df: pd.DataFrame, date: str, factor: float, tol: float = 0.35):
    """기준지수 변경(예: 코스닥 2004-01-26, ×10) 처리.

    경계 전후 종가 비율이 factor 근처면 '미수정'으로 보고 이전 구간에 factor 를 곱한다.
    비율이 1 근처면 '이미 소급 수정됨'으로 보고 아무것도 하지 않는다(10을 다시 곱하지 않음).
    둘 다 아니면 판단 불가로 표시한다.
    """
    b = pd.Timestamp(date)
    before, after = df.loc[df.index < b, "Close"].dropna(), df.loc[df.index >= b, "Close"].dropna()
    if before.empty or after.empty:
        return df, {"unit_break": "경계 전후 자료 없음(판단 불가)", "ratio": None}
    ratio = float(after.iloc[0] / before.iloc[-1])
    if abs(ratio / factor - 1) <= tol:
        df = df.copy()
        cols = [c for c in ("Open", "High", "Low", "Close", "AdjClose") if c in df.columns]
        df.loc[df.index < b, cols] = df.loc[df.index < b, cols] * factor
        return df, {"unit_break": f"미수정 원자료 → {date} 이전 ×{factor} 적용", "ratio": ratio}
    if abs(ratio - 1) <= tol:
        return df, {"unit_break": "이미 소급 수정됨 → 변환 없음", "ratio": ratio}
    return df, {"unit_break": "경계 비율 이상(판단 불가, 사람 확인 필요)", "ratio": ratio}
