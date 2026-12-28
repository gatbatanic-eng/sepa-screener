"""예상 범위 계산. 기준일까지 알 수 있었던 값만 쓴다."""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import config


def _prepare(close: pd.Series) -> dict:
    log = np.log(close.astype(float))
    r2 = log.diff() ** 2
    var = (config.RECENT_WEIGHT * r2.ewm(span=config.EWM_SPAN).mean()
           + (1 - config.RECENT_WEIGHT) * r2.expanding(config.MIN_LONG_VOL).mean())
    ma50, ma200 = close.rolling(50).mean(), close.rolling(200).mean()
    trend = ((close > ma200) * 2 + (close > ma50) * 1).where(ma200.notna())
    return {"log": log.to_numpy(), "var": var.to_numpy(), "trend": trend.to_numpy(dtype=float)}


def _at(p: dict, h: int, pos: int) -> dict | None:
    if pos + 1 < config.MIN_HISTORY:
        return None
    scale = float(np.sqrt(p["var"][pos] * h))
    if not np.isfinite(scale) or scale <= 0:
        return None
    # 시작점 i의 결과는 i+h에 나온다. i+h <= pos 인 것만 쓴다.
    past = p["log"][h:pos + 1] - p["log"][:pos + 1 - h]
    past_scale = np.sqrt(p["var"][:pos + 1 - h] * h)
    ok = np.isfinite(past_scale) & (past_scale > 0)
    past, past_scale, trend = past[ok], past_scale[ok], p["trend"][:pos + 1 - h][ok]
    if len(past) < config.MIN_LONG_VOL:
        return None
    raw = np.quantile(past / past_scale, config.QUANTILES) * scale
    base = float((past > 0).mean())
    same = past[trend == p["trend"][pos]]
    n = len(same) / h                                   # 겹치는 기간을 뺀 대략의 독립 표본 수
    p_up = (float((same > 0).sum()) / h + config.TREND_PRIOR * base) / (n + config.TREND_PRIOR)
    return {"h": h, "raw": [float(x) for x in raw],
            "simple": [float(x) for x in np.quantile(past, config.QUANTILES)],
            "scale": scale, "trend": int(p["trend"][pos]), "pUp": p_up, "pBase": base}


def forecast_at(close: pd.Series, h: int, pos: int = -1) -> dict | None:
    """close의 pos 시점에서 h거래일 뒤 로그수익률의 하단·중간·상단. 기록이 모자라면 None."""
    if len(close) == 0:
        return None
    return _at(_prepare(close), h, pos % len(close))


def replay(close: pd.Series, h: int) -> list[dict]:
    """과거에도 매주(5거래일마다) 예측했다고 보고 실제 값을 붙인다. 보정 전 범위 기준."""
    p, out = _prepare(close), []
    for pos in range(config.MIN_HISTORY - 1, len(close) - h, config.REPLAY_STEP):
        f = _at(p, h, pos)
        if f:
            out.append({**f, "pos": pos, "band": f["raw"], "basis": close.index[pos], "target": close.index[pos + h],
                        "actual": float(p["log"][pos + h] - p["log"][pos])})
    return out


def apply_multiplier(raw: list[float], m: float) -> list[float]:
    lo, mid, hi = raw
    return [mid - m * (mid - lo), mid, mid + m * (hi - mid)]
