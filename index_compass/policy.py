"""5단계: 비중 규칙, 비교 기준선, 성과 지표."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .execution import simulate
from .model import logit


def raw_weight(PC, model, cfg, PA=None, PB=None) -> pd.Series:
    w = cfg["model"]["weight"]
    d = lambda P: pd.Series(logit(P[model].to_numpy()) - logit(P["base"].to_numpy()), index=P.index)  # noqa: E731
    out = w["center"] - w["k_c"] * d(PC)
    if PA is not None:
        out = out + w["k_ab"] * (0.3 * d(PA) + 0.7 * d(PB))
    return out


def discretize(raw: pd.Series, cfg: dict) -> pd.Series:
    """20~100%, 10%p 반올림, 변경 후 최소 5거래일 유지. 결측이면 직전 목표 유지."""
    c = cfg["weights"]
    out, cur, since = [], None, 10 ** 9
    for v in raw.to_numpy(float):
        since += 1
        if not np.isnan(v):
            t = round(float(np.clip(np.floor(v / c["step"] + 0.5 + 1e-9) * c["step"], c["min"], c["max"])), 2)
            if cur is None or (t != cur and since >= c["min_hold_days"]):
                cur, since = t, 0
        out.append(np.nan if cur is None else cur)
    return pd.Series(out, index=raw.index)


def changes_only(w: pd.Series) -> pd.Series:
    return w[w.ne(w.shift(1)) & w.notna()]


def month_ends(days: pd.DatetimeIndex, sessions: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """달력상 그 달의 마지막 거래일(다음 세션이 다음 달). 자료의 끝을 월말로 착각하지 않는다."""
    nxt = sessions[np.minimum(sessions.searchsorted(days, side="right"), len(sessions) - 1)]
    return days[nxt.month != days.month]


def fixed_targets(by_year: dict, days, sessions) -> pd.Series:
    me = set(month_ends(days, sessions))
    first = {days[days.year == y][0] for y in sorted(set(days.year))}
    keep = [d for d in days if d in me or d in first]
    return pd.Series([by_year[d.year] for d in keep], index=pd.DatetimeIndex(keep))


def trend_targets(price: pd.Series, days, sessions, cfg) -> pd.Series:
    b = cfg["model"]["trend_baseline"]
    m = price[month_ends(price.index, sessions)]
    s = pd.Series(np.where(m >= m.rolling(b["months"]).mean(), b["above"], b["below"]), index=m.index)
    s = s[m.rolling(b["months"]).mean().notna()]
    t = s.reindex(days)
    if np.isnan(t.iloc[0]):
        t.iloc[0] = s[s.index < days[0]].iloc[-1]
    return changes_only(t.ffill())


def run_account(price, cash, targets, days, cost):
    p = price.reindex(days)
    return simulate(p, cash, targets, cost, w0=float(targets.iloc[0]))


def metrics(sim: pd.DataFrame, price, cash) -> dict:
    nav = sim["nav"]
    r = nav.pct_change().dropna()
    c = cash.reindex(r.index)
    a = price.reindex(nav.index).pct_change().dropna()
    ex = r - c
    yrs = (nav.index[-1] - nav.index[0]).days / 365.25
    dd = nav / nav.cummax() - 1
    under, longest, start = dd < 0, 0, None
    for d, u in under.items():
        if u and start is None:
            start = d
        if start is not None:
            longest = max(longest, (d - start).days)
        if not u:
            start = None
    held = sim["weight_after_close"].shift(1).reindex(r.index)
    up = a > c
    return {"CAGR": float(nav.iloc[-1] ** (1 / yrs) - 1), "샤프": float(ex.mean() / ex.std() * np.sqrt(252)),
            "최대낙폭": float(dd.min()), "최장 회복일(달력)": longest,
            "회복 완료": bool(dd.iloc[-1] >= 0 or start is None), "연 회전율": float(sim["turnover"].sum() / yrs),
            "매매 횟수": int((sim["turnover"] > 1e-12).sum()), "평균 비중": float(held.mean()),
            "놓친 상승(연)": float(((1 - held) * (a - c))[up].sum() / yrs)}


def ex_period_sharpe(sim, cash, a, b) -> float:
    r = sim["nav"].pct_change().dropna()
    e = (r - cash.reindex(r.index))
    e = e[(e.index < pd.Timestamp(a)) | (e.index > pd.Timestamp(b))]
    return float(e.mean() / e.std() * np.sqrt(252))
