"""현금 수익률 변환과 이자 계산 (비교 계산용, 신호 아님)."""
from __future__ import annotations

import pandas as pd


def discount_to_bey(discount_pct: pd.Series, days: int = 91) -> pd.Series:
    """T-bill 할인율(%) → 채권등가 투자수익률(%). BEY = 365·d / (360 − d·t)."""
    d = discount_pct / 100.0
    return 100.0 * 365.0 * d / (360.0 - d * days)


def daily_growth(rate_pct: pd.Series, sessions: pd.DatetimeIndex, daycount: int = 365,
                 max_stale_days: int = 10) -> pd.Series:
    """거래일 사이 현금 수익률(단리). 휴일 포함 경과 달력일로 이자를 계산한다.

    session[i-1] → session[i] 이자 = r · (경과 달력일)/daycount,
    r = session[i-1] 당일 또는 그 이전 마지막 고시 금리(채권시장 휴장일 대비).
    마지막 고시가 max_stale_days 보다 오래됐으면 비워 둔다(0이나 중립값으로 채우지 않는다).
    """
    sessions = pd.DatetimeIndex(sessions)
    r = rate_pct.dropna().sort_index()
    pos = r.index.searchsorted(sessions, side="right") - 1
    vals, ages = [], []
    for s, p in zip(sessions, pos):
        if p < 0:
            vals.append(float("nan")); ages.append(None); continue
        vals.append(float(r.iloc[p])); ages.append((s - r.index[p]).days)
    rate_at = pd.Series(vals, index=sessions)
    stale = pd.Series([a is None or a > max_stale_days for a in ages], index=sessions)
    rate_at[stale] = float("nan")
    gap = pd.Series(sessions, index=sessions).diff().dt.days
    out = rate_at.shift(1) / 100.0 * gap / daycount
    out.name = "cash_return"
    return out
