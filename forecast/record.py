"""예측 원본 기록. 한 번 쓰면 고치지 않고, 지난 날의 예측을 나중에 만들지 않는다."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pandas as pd

from . import config, model


def write_once(path: Path, obj) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, indent=1, allow_nan=False)
    try:
        with open(path, "x", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except FileExistsError:
        return False
    return True


def _moment(day: dt.date, offset: tuple[int, int]) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(offset[1]), dt.timezone.utc) + dt.timedelta(days=offset[0])


def last_close(market: str, now: dt.datetime) -> str:
    """종가가 확정됐어야 하는 가장 최근 평일. 휴장일은 모르므로 평일로만 센다."""
    day = now.date()
    while day.weekday() > 4 or _moment(day, config.CLOSE_FINAL[market]) > now:
        day -= dt.timedelta(days=1)
    return day.isoformat()


def choose_basis(market: str, latest: str | None, now: dt.datetime) -> str | None:
    """기준일. 최근 평일 종가가 있고 다음 장이 열리기 전일 때만 기록한다.

    종가가 없으면 휴장이거나 시세가 늦은 것이다. 휴장이면 직전 거래일 예측이 이미 있으므로 새로 만들 것이 없다.
    """
    day = last_close(market, now)
    if latest != day:
        return None
    following = dt.date.fromisoformat(day) + dt.timedelta(days=1)
    while following.weekday() > 4:
        following += dt.timedelta(days=1)
    return day if now < _moment(following, config.NEXT_OPEN[market]) else None


def make_record(market: str, basis: str, now: dt.datetime, targets: list[dict], closes: dict[str, pd.Series],
                multipliers: dict[str, float]) -> dict:
    items, skipped = [], []
    for t in targets:
        s = closes.get(t["symbol"])
        reason = None
        if s is None:
            reason = "가격 수집 실패"
        elif s.index[-1] != basis:
            reason = f"최신 종가 없음 (마지막 {s.index[-1]})"
        elif len(s) < config.MIN_HISTORY:
            reason = f"기록 부족 ({len(s)}거래일)"
        made = [] if reason else [f for h in config.HORIZONS if (f := model.forecast_at(s, h))]
        if not reason and len(made) < len(config.HORIZONS):
            reason = "변동폭을 계산할 수 없음"
        if reason:
            skipped.append({"symbol": t["symbol"], "name": t["name"], "reason": reason})
            continue
        for f in made:
            m = multipliers.get(f"{t['group']}:{f['h']}", 1.0)
            items.append({**{k: t[k] for k in ("symbol", "name", "market", "group")}, "method": config.METHOD, "basis": basis,
                          "price": float(s.iloc[-1]), "multiplier": m, "band": model.apply_multiplier(f["raw"], m), **f})
    return {"market": market, "basis": basis, "createdAt": now.isoformat(timespec="seconds"),
            "items": items, "skipped": skipped}
