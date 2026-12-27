"""2단계 목표변수(라벨).

체결: 판단일 t 종가로 신호 → 다음 현지 거래일 e 종가 체결.
  R(h) = P(e+h) / P(e) − 1                     (h = 20, 60 거래일)
  A/B  = R(h) > 같은 기간(e→e+h) 현금 수익률      "현금 초과"
  A0/B0= R(h) > 0                               보조(단순 상승)
  C    = e~e+60 종가 경로에서 그때까지 최고 종가 대비 −10% 이하가 된 적 있음
  C2   = e+1~e+60 최저 종가 ≤ e 종가 × 0.9       보조. 미래 일중 저가는 쓰지 않는다.

라벨 종료일은 거래소 달력으로 센 실제 날짜다(A: e+20, B·C: e+60 → t 기준 t+21, t+61 거래일).
정답 확정 시각 = 그 종료일의 실제 마감 시각(UTC). 가격이 없거나 개발 종료일을 넘으면 미확정(NaN)이며
0으로 채우지 않는다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .calendars import close_times_utc, get_cal


def tr_from_adjclose(adj: pd.Series) -> pd.Series:
    """수정종가의 일간 비율만 써서 앞에서부터 누적한 총수익 지수(첫 값 1).

    수정종가 수준은 미래 배당이 생기면 과거 값이 다시 계산되지만, 이렇게 누적한 지수의
    과거 값은 그 뒤 자료에 영향받지 않는다.
    """
    a = adj.dropna()
    return (a / a.shift(1)).fillna(1.0).cumprod().rename("TR")


def _positions(dates: pd.DatetimeIndex, sess: pd.DatetimeIndex) -> np.ndarray:
    pos = sess.get_indexer(dates)
    if (pos < 0).any():
        bad = dates[pos < 0][:5]
        raise ValueError(f"달력에 없는 관측일: {list(bad.date)}")
    return pos


def build_labels(price: pd.Series, calendar: str, horizons=(20, 60), c_window: int = 60,
                 c_drawdown: float = 0.10, cash_ret: pd.Series | None = None,
                 last_data_date=None) -> pd.DataFrame:
    """price: 관측일 인덱스 종가. cash_ret: 거래일별 현금 수익률(직전 거래일→당일), 없으면 A/B 미산출.

    last_data_date: 이 날짜 이후 가격은 '아직 모른다'로 취급(개발 종료일). 기본은 price 마지막 날.
    """
    price = price.dropna().sort_index()
    last = pd.Timestamp(last_data_date) if last_data_date is not None else price.index.max()
    sess = get_cal(calendar).sessions
    sess = sess[sess >= price.index.min()]
    P = price.reindex(sess)
    P[sess > last] = np.nan
    Pv = P.to_numpy(dtype=float)
    n = len(sess)
    pos = _positions(price.index, sess)

    def at(k):  # 범위 밖이면 NaN
        out = np.full(len(k), np.nan)
        ok = (k >= 0) & (k < n)
        out[ok] = Pv[k[ok]]
        return out

    def date_at(k):
        out = pd.Series(pd.NaT, index=range(len(k)), dtype="datetime64[ns]")
        ok = k < n
        out[ok] = sess[k[ok]]
        return pd.DatetimeIndex(out)

    df = pd.DataFrame(index=price.index)
    df.index.name = "t"
    e = pos + 1
    df["e"] = date_at(e)
    pe = at(e)

    if cash_ret is not None:
        g = cash_ret.reindex(sess).to_numpy(dtype=float)
        logg = np.log1p(np.where(np.isnan(g), 0.0, g))
        cum = np.concatenate([[0.0], np.cumsum(logg)])          # cum[k] = Σ g[0..k-1]
        nanc = np.concatenate([[0], np.cumsum(np.isnan(g))])
    for h, tag in zip(horizons, ("A", "B")):
        k = e + h
        ph = at(k)
        R = ph / pe - 1
        df[f"R{h}"] = R
        df[f"end_{h}"] = date_at(k)
        df[f"A0_{h}"] = np.where(np.isnan(R), np.nan, (R > 0).astype(float))
        if cash_ret is not None:
            ok = k < n
            cr = np.full(len(k), np.nan)
            kk, ee = k[ok], e[ok]
            # 현금 수익률 e→e+h = Π(1+g[j]), j = e+1..e+h
            has_nan = (nanc[kk + 1] - nanc[ee + 1]) > 0
            val = np.expm1(cum[kk + 1] - cum[ee + 1])
            val[has_nan] = np.nan
            cr[ok] = val
            df[f"cash{h}"] = cr
            df[tag] = np.where(np.isnan(R) | np.isnan(cr), np.nan, (R > cr).astype(float))
        else:
            df[f"cash{h}"] = np.nan
            df[tag] = np.nan

    # C: 경로 e..e+W (W+1개 종가), 직전 최고 대비 하락
    W = c_window
    padded = np.concatenate([Pv, np.full(W + 2, np.nan)])
    win = np.lib.stride_tricks.sliding_window_view(padded, W + 1)   # win[j] = P[j..j+W]
    paths = win[np.minimum(e, len(win) - 1)]
    complete = ~np.isnan(paths).any(axis=1) & (e + W < n)
    runmax = np.maximum.accumulate(np.where(np.isnan(paths), -np.inf, paths), axis=1)
    worst = np.min(paths / runmax - 1, axis=1)
    df["C_worst_dd"] = np.where(complete, worst, np.nan)
    df["C"] = np.where(complete, (worst <= -c_drawdown + 1e-12).astype(float), np.nan)
    low = np.min(paths[:, 1:], axis=1)
    df["C2"] = np.where(complete, (low <= (1 - c_drawdown) * paths[:, 0] + 1e-12).astype(float), np.nan)
    df[f"end_C"] = date_at(e + W)

    for col in [c for c in df.columns if c.startswith("end_")]:
        df[col.replace("end_", "known_utc_")] = close_times_utc(calendar, df[col]).to_numpy()
    return df


def matured(labels: pd.DataFrame, label: str, cutoff_utc: pd.Timestamp) -> pd.Series:
    """cutoff(테스트 첫 판단 시각) '전에' 정답이 확정된 행만 True. 미확정·NaN 은 False."""
    key = {"A": "20", "A0_20": "20", "B": "60", "A0_60": "60", "C": "C", "C2": "C"}.get(label)
    if key is None:
        raise ValueError(label)
    known = labels[f"known_utc_{key}"]
    return labels[label].notna() & known.notna() & (known < cutoff_utc)
