"""거래일 달력, 마감 시각, 판단 시각, 공개 시점(as-of) 정렬.

모든 시각은 UTC Timestamp(tz-aware)로 다룬다.
- 마감 시각은 exchange_calendars 의 실제 세션 마감(조기 폐장·서머타임 반영).
- 판단 시각은 '원래 판단 시각' 공식으로만 계산한다(실행 시각 now() 를 쓰지 않는다).
"""
from __future__ import annotations

from datetime import time
from functools import lru_cache

import exchange_calendars as xc
import pandas as pd

KST = "Asia/Seoul"


@lru_cache(maxsize=8)
def get_cal(name: str, start: str = "1990-01-01", end: str = "2027-12-31"):
    return xc.get_calendar(name, start=start, end=end)


def sessions(name: str, start, end) -> pd.DatetimeIndex:
    s = get_cal(name).sessions
    return s[(s >= pd.Timestamp(start)) & (s <= pd.Timestamp(end))]


def close_times_utc(name: str, dates) -> pd.Series:
    """관측일(세션) → 실제 마감 시각(UTC). 세션이 아니면 NaT."""
    cal = get_cal(name)
    idx = pd.DatetimeIndex(pd.to_datetime(dates)).normalize()
    closes = cal.schedule["close"]
    if closes.dt.tz is None:  # exchange_calendars 는 UTC 기준 naive 로 줄 수 있다
        closes = closes.dt.tz_localize("UTC")
    out = closes.dt.tz_convert("UTC").reindex(idx)
    out.index = idx
    out.name = "available_utc"
    return out


def _at_local(day: pd.Timestamp, hhmm: str, tz: str) -> pd.Timestamp:
    h, m = map(int, hhmm.split(":"))
    return pd.Timestamp.combine(pd.Timestamp(day).date(), time(h, m)).tz_localize(tz).tz_convert("UTC")


def kr_decision_utc(kr_date) -> pd.Timestamp:
    """한국 시장일 t 의 판단 시각 = t 20:00 KST."""
    return _at_local(pd.Timestamp(kr_date), "20:00", KST)


def us_decision_utc(us_date) -> pd.Timestamp:
    """미국 시장일 t 의 판단 시각 = 그 다음 한국 날짜 07:00 KST (미국 금요일 → 한국 토요일)."""
    return _at_local(pd.Timestamp(us_date) + pd.Timedelta(days=1), "07:00", KST)


def lagged_available_utc(dates, calendar: str, lag_bdays: int, hhmm: str, tz: str) -> pd.Series:
    """관측일 d 가 달력 기준 lag_bdays 영업일 뒤 hhmm(tz)에 공개됐다고 가정한 시각.

    관측일이 달력상 휴장일이면(예: 채권시장만 열린 날) 그 날 이후 첫 영업일을 0번째로 센다.
    """
    sess = get_cal(calendar).sessions
    idx = pd.DatetimeIndex(pd.to_datetime(dates)).normalize()
    pos = sess.searchsorted(idx, side="left")  # d 이상인 첫 세션 위치
    tgt = pos + lag_bdays
    out = []
    for i, t in zip(idx, tgt):
        if t >= len(sess):
            out.append(pd.NaT)
        else:
            out.append(_at_local(sess[t], hhmm, tz))
    return pd.Series(pd.DatetimeIndex(out, tz="UTC") if out else pd.DatetimeIndex([], tz="UTC"),
                     index=idx, name="available_utc")


def available_utc(dates, rule: dict) -> pd.Series:
    if rule["type"] == "market_close":
        return close_times_utc(rule["calendar"], dates)
    if rule["type"] == "lagged":
        return lagged_available_utc(dates, rule["calendar"], int(rule["lag_bdays"]), rule["time"], rule["tz"])
    raise ValueError(f"알 수 없는 공개 규칙: {rule}")


def asof(values: pd.Series, available: pd.Series, decision_utc: pd.Timestamp):
    """판단 시각까지 공개된 마지막 관측값과 그 관측일. 없으면 (None, None).

    values, available 은 같은 관측일 인덱스. 판단 시각 이후 값은 절대 쓰지 않는다.
    결측(NaN) 관측은 건너뛰되 채우지 않는다.
    """
    ok = values.notna() & available.notna() & (available <= decision_utc)
    if not ok.any():
        return None, None
    d = values.index[ok][-1]
    return float(values.loc[d]), d
