"""범위 폭 보정. 채점 결과가 충분할 때만, 28일마다 조금씩 옮긴다."""
from __future__ import annotations

import datetime as dt

import numpy as np

from . import config


def _target(needs: list[float]) -> float:
    return float(np.quantile(needs, config.QUANTILES[2] - config.QUANTILES[0]))


def step(old: float, needs: list[float]) -> float:
    new = np.clip(_target(needs), old * (1 - config.STEP_LIMIT), old * (1 + config.STEP_LIMIT))
    return round(float(np.clip(new, *config.MULTIPLIER_RANGE)), 4)


def update(state: dict, summaries: dict[str, dict], needs: dict[str, list[float]], today: str) -> dict:
    if (dt.date.fromisoformat(today) - dt.date.fromisoformat(state["checked"])).days < config.CALIBRATE_DAYS:
        return state
    mult, history = dict(state["multipliers"]), list(state["history"])
    for key, old in state["multipliers"].items():
        s = summaries.get(key, {})
        if s.get("status") != "ok":
            continue
        new = step(old, needs[key])
        if new != old:
            mult[key] = new
            history.append({"date": today, "key": key, "from": old, "to": new, "n": s["n"], "windows": s["windows"]})
    return {"multipliers": mult, "checked": today, "history": history}
