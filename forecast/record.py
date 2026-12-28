"""예측 원본 기록. 한 번 쓰면 고치지 않고, 지난 주 예측을 나중에 만들지 않는다."""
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


def week(now: dt.datetime) -> tuple[str, str]:
    """now가 속한 주의 월요일과 금요일."""
    monday = now.date() - dt.timedelta(days=now.weekday())
    return monday.isoformat(), (monday + dt.timedelta(days=4)).isoformat()


def is_window(now: dt.datetime) -> bool:
    """금요일 장이 모두 끝나고 월요일 장이 열리기 전(UTC 토요일~일요일 21시)."""
    return now.weekday() == 5 or (now.weekday() == 6 and now.hour < 21)


def choose_basis(latest: str | None, now: dt.datetime, final: bool) -> str | None:
    """기준일. 금요일 종가가 없으면 첫 실행은 기다리고, 마지막 실행은 휴장으로 보고 그 주의 마지막 종가를 쓴다."""
    monday, friday = week(now)
    if not latest or not is_window(now) or not monday <= latest <= friday:
        return None
    return latest if latest == friday or final else None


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
            "fridayMissing": basis != week(now)[1], "items": items, "skipped": skipped}
