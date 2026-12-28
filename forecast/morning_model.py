"""개장 전 한국장 예측 계산. 간밤 미국장과 직전 등락으로 그날의 시가·종가를 예측한다.

종목마다 능형 회귀를 하나씩 쓴다. 값은 모두 최근 변동성으로 나눠 맞추고, 확률과 범위는 과거 오차의 분포에서 얻는다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import config

US = {"^GSPC": "S&P500", "^NDX": "나스닥100", "^SOX": "반도체지수", "^VIX": "VIX"}
FEATURES = ["own", *US]


def features(kr: pd.DataFrame, us: pd.DataFrame, day: str | None = None) -> pd.DataFrame:
    """행 = 한국 거래일(day가 있으면 아직 열리지 않은 그날도). kr·us의 인덱스는 날짜 문자열, us는 네 지수의 종가."""
    kr = kr[kr.index < day] if day else kr
    days = list(kr.index) + ([day] if day else [])
    close = np.log(kr["Close"].to_numpy(dtype=float))
    ret = np.diff(close, prepend=np.nan)
    vol = np.sqrt((pd.Series(ret) ** 2).ewm(span=config.EWM_SPAN).mean()).to_numpy()
    n, prev = len(kr), np.arange(len(days)) - 1                       # days[i]의 직전 거래일 위치
    us = us.dropna()
    level, dates = np.log(us[list(US)].to_numpy(dtype=float)), np.array(us.index)
    seen = np.searchsorted(dates, np.array(days), side="left") - 1    # 그날 개장 전에 끝난 마지막 미국장
    out = pd.DataFrame(index=days)
    pick = lambda a: np.where(prev >= 0, a[np.maximum(prev, 0)], np.nan)  # noqa: E731
    out["base"], out["own"], out["vol"] = np.where(prev >= 0, np.array(days)[prev], ""), pick(ret), pick(vol)
    ok = (prev >= 0) & (seen >= 0) & (np.roll(seen, 1) >= 0)
    for j, name in enumerate(US):
        # 직전 한국장 개장 전에 알던 값 이후의 변화. 연휴 뒤에는 여러 날치가 쌓인다.
        out[name] = np.where(ok, level[np.maximum(seen, 0), j] - level[np.maximum(np.roll(seen, 1), 0), j], np.nan)
    out["fresh"] = ok & (seen != np.roll(seen, 1))                    # 새로 끝난 미국장이 있는 날만 예측한다
    prev_close = pick(close)
    opening = kr["Open"].to_numpy(dtype=float)
    out["open"] = np.append(np.log(np.where(opening > 0, opening, np.nan)), [np.nan] * (len(days) - n)) - prev_close
    out["close"] = np.append(close, [np.nan] * (len(days) - n)) - prev_close
    return out


def usable(rows: pd.DataFrame) -> pd.DataFrame:
    return rows[rows["fresh"] & (rows["vol"] > 0)].dropna(subset=FEATURES)


def fit(rows: pd.DataFrame, target: str) -> dict | None:
    rows = rows.dropna(subset=[target])
    if len(rows) < config.MORNING_MIN_HISTORY:
        return None
    x = rows[FEATURES].to_numpy() / rows["vol"].to_numpy()[:, None]
    y = np.clip((rows[target] / rows["vol"]).to_numpy(), -5, 5)
    mean, std = x.mean(0), x.std(0)
    z = (x - mean) / std
    beta = np.linalg.solve(z.T @ z + config.MORNING_RIDGE * len(z) * np.eye(z.shape[1]), z.T @ (y - y.mean()))
    actual = rows[target].to_numpy()
    moved = actual[actual != 0]
    return {"mean": mean, "std": std, "beta": beta, "const": y.mean(), "error": np.sort(y - y.mean() - z @ beta),
            "plain": np.quantile(y, config.QUANTILES), "pBase": float((moved > 0).mean())}


def predict(m: dict, rows: pd.DataFrame) -> list[dict]:
    """로그수익률 기준 하단·중간·상단, 상승 확률, 지표별 기여. simple은 미국장을 보지 않은 범위."""
    vol = rows["vol"].to_numpy()
    moves = rows[FEATURES].to_numpy(dtype=float)
    parts = m["beta"] * (moves / vol[:, None] - m["mean"]) / m["std"]
    mid = m["const"] + parts.sum(1)
    spread = np.quantile(m["error"], config.QUANTILES)
    up = 1 - np.searchsorted(m["error"], -mid, side="right") / len(m["error"])
    return [{"raw": [float((mid[i] + q) * v) for q in spread], "simple": [float(q * v) for q in m["plain"]],
             "pUp": round(float(up[i]), 4), "pBase": round(m["pBase"], 4),
             "reasons": [{"key": f, "move": float(moves[i, j]), "effect": float(parts[i, j] * v)} for j, f in enumerate(FEATURES)]}
            for i, v in enumerate(vol)]


def replay(rows: pd.DataFrame, target: str) -> list[dict]:
    """해마다 그 전해까지의 자료로만 맞춘 뒤 그해를 예측했다고 보고 결과를 붙인다."""
    out, years = [], rows.index.str[:4]
    for year in sorted(set(years)):
        m, now = fit(rows[years < year], target), rows[years == year].dropna(subset=[target])
        if m and len(now):
            out += [{**p, "band": p["raw"], "basis": b, "target": d, "actual": float(a)}
                    for p, b, d, a in zip(predict(m, now), now["base"], now.index, now[target])]
    return out
