"""만기 채점과 집계."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from . import config


def _pinball(band: list[float], a: float) -> float:
    lo, hi = band[0], band[2]
    return max(0.1 * (a - lo), -0.9 * (a - lo)) + max(0.9 * (a - hi), -0.1 * (a - hi))


def score_item(item: dict, actual: float) -> dict:
    raw, band = item["raw"], item["band"]
    side = raw[2] - raw[1] if actual >= raw[1] else raw[1] - raw[0]
    outside = max(band[0] - actual, actual - band[2], 0.0)
    up = float(actual > 0)
    return {"actual": actual, "hit": band[0] <= actual <= band[2], "hitRaw": raw[0] <= actual <= raw[2],
            "need": abs(actual - raw[1]) / side if side > 0 else None,      # 원래 범위를 몇 배로 했어야 들어왔나
            "loss": _pinball(band, actual), "lossRaw": _pinball(raw, actual), "lossSimple": _pinball(item["simple"], actual),
            "brier": (item["pUp"] - up) ** 2, "brierBase": (item["pBase"] - up) ** 2,
            "bigMiss": outside >= (band[2] - band[0]) / 2}


def actual_return(item: dict, close: pd.Series | None, sessions: list[str], today: str) -> dict | None:
    """만기 수익률. 아직 만기 전이거나 자료가 늦으면 None(다음에 다시 시도)."""
    after = [d for d in sessions if d > item["basis"]]      # sessions에는 확정된 거래일만 있다
    if len(after) < item["h"]:
        return None
    target = after[item["h"] - 1]
    if close is not None and item["basis"] in close.index and target in close.index:
        return {"status": "complete", "target": target, "actual": float(np.log(close[target] / close[item["basis"]]))}
    arrived = close is not None and close.index[-1] > target
    waited = (dt.date.fromisoformat(today) - dt.date.fromisoformat(target)).days
    if arrived or waited > config.GIVE_UP_DAYS:
        return {"status": "unavailable", "target": target, "reason": "기준일 또는 만기일 가격 없음"}
    return None


def windows(rows: list[dict]) -> int:
    """기간이 서로 겹치지 않는 구간 수."""
    n, end = 0, ""
    for target, basis in sorted({(r["target"], r["basis"]) for r in rows}):
        if basis >= end:
            n, end = n + 1, target
    return n


def summarize(rows: list[dict], min_windows: int = config.MIN_WINDOWS) -> dict:
    if not rows:
        return {"status": "none", "n": 0, "windows": 0}
    w, n = windows(rows), len(rows)
    total = lambda k: sum(r[k] for r in rows)  # noqa: E731
    gain = lambda a, b: round(1 - total(a) / total(b), 4) if total(b) else None  # noqa: E731
    return {"status": "ok" if n >= config.MIN_N and w >= min_windows else "thin", "n": n, "windows": w,
            "hits": int(total("hit")), "hitRate": round(total("hit") / n, 4), "hitRateRaw": round(total("hitRaw") / n, 4),
            "vsSimple": gain("loss", "lossSimple"), "calibrationGain": gain("loss", "lossRaw"),
            "brier": round(total("brier") / n, 4), "brierBase": round(total("brierBase") / n, 4)}
