"""아침 예측 실행: 채점 → 보정 → 오늘 한국장 예측 기록 → 화면 자료.

    python -m forecast.morning

미국장이 끝난 뒤 한국장이 열리기 전에만 기록한다. 그 밖의 시각에 돌면 채점과 화면만 갱신한다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
from pathlib import Path

import numpy as np
import pandas as pd

from ledger.store import read_json, write_json

from . import calibrate, config, model, morning_model, prices, record, score

TARGETS = ("open", "close")
KEYS = [f"{g}:{t}" for g in config.GROUPS for t in TARGETS]
BINS = (0.5, config.WEAK_SIGNAL, 0.6, 0.7, 1.01)       # 신호 세기 구간


def target_day(now: dt.datetime) -> str | None:
    """지금 예측할 한국 거래일. 기록할 시간대가 아니거나 주말이면 None."""
    if (now.hour, now.minute) < config.MORNING_OPENS:
        return None
    day = now.date() + dt.timedelta(days=1)
    return day.isoformat() if day.weekday() < 5 else None


def last_us(day: str) -> str:
    """그날 한국장이 열리기 전에 끝난 마지막 미국 평일."""
    d = dt.date.fromisoformat(day) - dt.timedelta(days=1)
    while d.weekday() > 4:
        d -= dt.timedelta(days=1)
    return d.isoformat()


def strength(p: float) -> int:
    return int(np.searchsorted(BINS, max(p, 1 - p), side="right")) - 1


def _us(bars: dict[str, pd.DataFrame]) -> pd.DataFrame | None:
    if any(s not in bars for s in morning_model.US):
        return None
    return pd.DataFrame({s: bars[s]["Close"] for s in morning_model.US}).dropna()


def make_record(day: str, now: dt.datetime, targets: list[dict], bars: dict, us: pd.DataFrame | None, sessions: list[str],
                multipliers: dict[str, float]) -> tuple[dict | None, str | None]:
    """(기록, 기록하지 않은 사유)."""
    if us is None or not sessions:
        return None, "가격 수집 실패"
    if us.index[-1] != last_us(day):
        return None, f"새로 끝난 미국장이 없음 (마지막 {us.index[-1]}). 미국 휴장이거나 시세가 늦음"
    items, skipped = [], []
    for t in targets:
        kr, reason, made = bars.get(t["symbol"]), None, []
        if kr is None:
            reason = "가격 수집 실패"
        elif kr.index[-1] != sessions[-1]:
            reason = f"최신 종가 없음 (마지막 {kr.index[-1]})"
        else:
            rows = morning_model.usable(morning_model.features(kr, us, day))
            past, today = rows[rows.index < day], rows[rows.index == day]
            fits = {k: morning_model.fit(past, k) for k in TARGETS}
            if not len(today) or None in fits.values():
                reason = "기록 부족 또는 계산할 수 없음"
            else:
                made = [(k, morning_model.predict(m, today)[0]) for k, m in fits.items()]
        if reason:
            skipped.append({"symbol": t["symbol"], "name": t["name"], "reason": reason})
        for k, p in made:
            m = multipliers[f"{t['group']}:{k}"]
            items.append({**{f: t[f] for f in ("symbol", "name", "market", "group")}, "method": config.MORNING_METHOD, "h": k,
                          "basis": sessions[-1], "day": day, "price": float(kr["Close"].iloc[-1]), "multiplier": m,
                          "band": model.apply_multiplier(p["raw"], m), **p})
    if not items:
        return None, "예측할 수 있는 대상이 없음"
    return {"day": day, "basis": sessions[-1], "usDate": us.index[-1], "createdAt": now.isoformat(timespec="seconds"),
            "items": items, "skipped": skipped}, None


def actual(item: dict, kr: pd.DataFrame | None, sessions: list[str], today: str) -> dict | None:
    """실제 등락. 아직 모르면 None."""
    day, basis = item["day"], item["basis"]
    if not sessions or sessions[-1] < day:
        return None
    if day not in sessions:
        return {"status": "void", "reason": "한국 휴장"}
    if max(d for d in sessions if d < day) != basis:
        return {"status": "void", "reason": "예측 때 직전 종가가 늦게 들어옴"}
    if kr is not None and day in kr.index and basis in kr.index:
        value = kr.at[day, "Open" if item["h"] == "open" else "Close"]
        if value > 0:
            return {"status": "complete", "target": day, "actual": float(np.log(value / kr.at[basis, "Close"]))}
        return {"status": "unavailable", "reason": "시가 없음"}
    waited = (dt.date.fromisoformat(today) - dt.date.fromisoformat(day)).days
    if (kr is not None and kr.index[-1] > day) or waited > config.GIVE_UP_DAYS:
        return {"status": "unavailable", "reason": "거래정지 또는 가격 없음"}
    return None


def score_row(p: dict, value: float) -> dict:
    """등락이 0이면 방향은 채점하지 않는다."""
    return {**score.score_item(p, value), "strength": strength(p["pUp"]),
            "right": None if value == 0 else (p["pUp"] > 0.5) == (value > 0), "up": None if value == 0 else value > 0}


def summarize(rows: list[dict]) -> dict:
    out = score.summarize(rows, config.MORNING_MIN_DAYS)
    moved = [r for r in rows if r["right"] is not None]
    share = lambda v, k: {"n": len(v), "rate": round(sum(r[k] for r in v) / len(v), 4) if v else None}  # noqa: E731
    return {**out, "direction": share(moved, "right"), "alwaysUp": share(moved, "up"),
            "signal": share([r for r in moved if r["strength"] > 0], "right"),
            "bins": [share([r for r in moved if r["strength"] == b], "right") for b in range(len(BINS) - 1)]}


def _replay(saved: dict | None, targets: list[dict], bars: dict, us: pd.DataFrame | None, today: str) -> dict | None:
    """과거 재현. 방법이나 대상이 바뀔 때만 다시 계산한다."""
    ready = [t for t in targets if t["symbol"] in bars]
    have, known = {t["symbol"] for t in ready}, set((saved or {}).get("symbols", []))
    if saved and saved["method"] == config.MORNING_METHOD and have <= known <= {t["symbol"] for t in targets}:
        return saved
    if not ready or us is None:
        return saved
    rows: dict[str, list[dict]] = {k: [] for k in KEYS}
    for t in ready:
        data = morning_model.usable(morning_model.features(bars[t["symbol"]], us))
        for k in TARGETS:
            rows[f"{t['group']}:{k}"] += [{"basis": r["basis"], "target": r["target"], **score_row(r, r["actual"])}
                                          for r in morning_model.replay(data, k)]
    since = f"{int(today[:4]) - config.REPLAY_RECENT_YEARS}{today[4:]}"
    return {"method": config.MORNING_METHOD, "symbols": sorted(have), "madeOn": today, "recentSince": since,
            "summary": {k: summarize(v) for k, v in rows.items()},
            "recent": {k: summarize([r for r in v if r["target"] >= since]) for k, v in rows.items()}}


def _key(item: dict) -> str:
    return "|".join((item["day"], item["symbol"], item["h"], item["method"]))


def _load(folder: Path) -> list:
    return [read_json(p) for p in sorted(folder.glob("*.json"))]


def run(now: dt.datetime, root: Path = config.ROOT, fetch=prices.fetch_bars, cfg: dict | None = None) -> dict:
    now = now.astimezone(dt.timezone.utc)
    today, targets = now.date().isoformat(), [t for t in (cfg or config.load())["targets"] if t["market"] == "kr"]
    store = root / "research" / "forecast" / "morning"
    records = _load(store / "records")
    outcomes = {k: v for month in _load(store / "outcomes") for k, v in month.items()}
    day = target_day(now)

    kr_last = record.last_close("kr", now)
    symbols = {i["symbol"]: kr_last for r in records for i in r["items"] if _key(i) not in outcomes}
    symbols.update({t["symbol"]: kr_last for t in targets})
    # 예측 시간대가 아니면 오늘 미국 일봉은 진행 중일 수 있으므로 어제까지만 쓴다.
    us_last = last_us(day) if day else (now.date() - dt.timedelta(days=1)).isoformat()
    symbols.update({s: us_last for s in morning_model.US})
    bars = fetch(symbols)
    us = _us(bars)
    sessions = sorted(set().union(*(bars[t["symbol"]].index for t in targets if t["group"] == "index" and t["symbol"] in bars)))

    changed = set()
    for item in (i for r in records for i in r["items"]):
        key = _key(item)
        got = None if key in outcomes else actual(item, bars.get(item["symbol"]), sessions, today)
        if got:
            if got["status"] == "complete":
                got.update(score_row(item, got["actual"]))
            outcomes[key] = {**{k: item[k] for k in ("symbol", "name", "group", "h", "basis", "day", "method", "pUp", "band")}, **got}
            changed.add(key[:7])
    done = [r for r in outcomes.values() if r["status"] == "complete" and r["method"] == config.MORNING_METHOD]
    by_key = {k: [r for r in done if f"{r['group']}:{r['h']}" == k] for k in KEYS}
    live = {k: summarize(v) for k, v in by_key.items()}

    replay = _replay(read_json(store / "replay.json"), targets, bars, us, today)
    state = read_json(store / "calibration.json") or {"multipliers": {k: 1.0 for k in KEYS}, "checked": today, "history": []}
    state = calibrate.update(state, live, {k: [r["need"] for r in v if r["need"] is not None] for k, v in by_key.items()}, today)

    reason = None
    if day and not any(r["day"] == day for r in records):
        made, reason = make_record(day, now, targets, bars, us, sessions, state["multipliers"])
        if made and record.write_once(store / "records" / f"{day}.json", made):
            records.append(made)

    latest = max(records, key=lambda r: r["day"], default=None)
    have, us_days = {r["day"] for r in records}, set(us.index) if us is not None else set()
    recent = []
    for d in sorted({r["day"] for r in done}, reverse=True)[:10]:
        rows = [r for r in done if r["day"] == d and r["h"] == "close" and r["right"] is not None]
        signal = [r for r in rows if r["strength"] > 0]
        recent.append({"day": d, "n": len(rows), "right": sum(r["right"] for r in rows),
                       "signalN": len(signal), "signalRight": sum(r["right"] for r in signal)})
    view = {"generatedAt": now.isoformat(timespec="seconds"), "method": config.MORNING_METHOD, "weak": config.WEAK_SIGNAL,
            "bins": list(BINS), "names": {**morning_model.US, "own": "직전 거래일 등락"},
            "day": latest and latest["day"], "basis": latest and latest["basis"], "usDate": latest and latest["usDate"],
            "items": [{**i, "result": outcomes.get(_key(i))} for i in latest["items"]] if latest else [],
            "skipped": latest["skipped"] if latest else [], "notMade": {"day": day, "reason": reason} if reason else None,
            "live": live, "replay": (replay or {}).get("summary", {}), "replayRecent": (replay or {}).get("recent", {}),
            "recent": recent, "multipliers": state["multipliers"], "calibrationHistory": state["history"],
            # 한국장이 열렸고 간밤 미국장도 있었는데 기록하지 못한 날
            "missed": [d for d in sessions if have and d > min(have) and d not in have and last_us(d) in us_days][-10:]}

    for month in changed:
        write_json(store / "outcomes" / f"{month}.json", {k: v for k, v in sorted(outcomes.items()) if k.startswith(month)})
    write_json(store / "calibration.json", state, indent=1)
    if replay:
        write_json(store / "replay.json", replay, indent=1)
    write_json(root / "docs" / "research" / "forecast_morning.json", view)
    return view


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=config.ROOT)
    ap.add_argument("--now", help="시험용 실행 시각(ISO). 실제 저장소에는 쓸 수 없다")
    a = ap.parse_args()
    if a.now and a.root.resolve() == config.ROOT:
        ap.error("--now는 소급 기록을 막기 위해 --root와 함께만 쓸 수 있습니다")
    v = run(dt.datetime.fromisoformat(a.now) if a.now else dt.datetime.now(dt.timezone.utc), a.root)
    print(f"아침 예측 {v['day']} {len(v['items'])}건 · 건너뜀 {len(v['skipped'])} · 미기록 사유 {v['notMade']}")
