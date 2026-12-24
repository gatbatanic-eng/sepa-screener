"""가상 계좌(자산 + 현금) 체결·수익 귀속 규칙. 전략은 없고 회계 규칙만 있다.

- 판단일 t 의 목표 비중은 다음 거래일 e 종가에 체결된다.
- t→e 수익은 기존 비중으로 계산하고, 새 비중은 e 종가 이후 수익부터 적용한다.
- 거래비용 = |가격 변동 후 실제 비중 − 목표 비중| × 편도 비용률 (계좌 가치 대비).
- 현금 수익은 cash_ret(직전 거래일→당일, 휴일 포함 경과일 반영)을 쓴다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def simulate(price: pd.Series, cash_ret: pd.Series, target_by_t: pd.Series, cost: float,
             w0: float = 1.0) -> pd.DataFrame:
    price = price.dropna().sort_index()
    days = price.index
    cr = cash_ret.reindex(days)
    # t 에서 정한 목표 → 다음 거래일 e 에 체결
    pos_t = days.get_indexer(target_by_t.index)
    if (pos_t < 0).any():
        raise ValueError("목표 비중의 판단일이 가격 거래일에 없음")
    exec_at = {}
    for p, w in zip(pos_t, target_by_t.to_numpy()):
        if p + 1 < len(days) and not np.isnan(w):
            exec_at[p + 1] = float(w)
    nav, w = 1.0, float(w0)
    rows = []
    for i, d in enumerate(days):
        if i == 0:
            rows.append((d, nav, w, 0.0, 0.0, np.nan))
            continue
        ra = price.iloc[i] / price.iloc[i - 1] - 1
        rc = cr.iloc[i]
        if np.isnan(rc):
            raise ValueError(f"{d.date()} 현금 수익률 결측 — 채우지 않고 중단")
        r = w * ra + (1 - w) * rc                        # 기존 비중으로 이 날 수익
        nav *= 1 + r
        w_drift = w * (1 + ra) / (1 + r)
        trade = c = 0.0
        if i in exec_at:
            trade = abs(exec_at[i] - w_drift)
            c = trade * cost
            nav *= 1 - c
            w = exec_at[i]
        else:
            w = w_drift
        rows.append((d, nav, w, trade, c, r))
    return pd.DataFrame(rows, columns=["date", "nav", "weight_after_close", "turnover", "cost", "gross_ret"]
                        ).set_index("date")
