"""주간 실행: 채점 → 보정 → 새 예측 기록 → 화면 자료.

    python -m forecast.main            # 첫 시도
    python -m forecast.main --final    # 그 주의 마지막 시도
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
from pathlib import Path

from ledger.store import read_json, write_json

from . import calibrate, config, model, prices, record, score

KEYS = [f"{g}:{h}" for g in config.GROUPS for h in config.HORIZONS]


def _load_records(folder: Path) -> list[dict]:
    return [read_json(p) for p in sorted(folder.glob("*.json"))]


def _sessions(targets: list[dict], closes: dict) -> dict[str, list[str]]:
    """시장별 거래일 = 그 시장 지수들의 날짜 합집합."""
    out: dict[str, set] = {}
    for t in targets:
        if t["group"] == "index" and t["symbol"] in closes:
            out.setdefault(t["market"], set()).update(closes[t["symbol"]].index)
    return {m: sorted(d) for m, d in out.items()}


def _score(records: list[dict], outcomes: dict, closes: dict, sessions: dict, today: str) -> dict:
    out = dict(outcomes)
    for item in (i for r in records for i in r["items"]):
        key = "|".join((item["basis"], item["symbol"], str(item["h"]), item["method"]))
        if key in out or item["market"] not in sessions:
            continue
        got = score.actual_return(item, closes.get(item["symbol"]), sessions[item["market"]], today)
        if not got:
            continue
        row = {**{k: item[k] for k in ("symbol", "name", "group", "h", "basis", "method", "trend", "scale", "band", "price")}, **got}
        if got["status"] == "complete":
            row.update(score.score_item(item, got["actual"]))
        out[key] = row
    return out


def _replay(saved: dict | None, targets: list[dict], closes: dict, today: str) -> dict | None:
    """과거 재현. 방법이나 대상이 바뀔 때만 다시 계산한다."""
    ready = [t for t in targets if t["symbol"] in closes]
    have, known = {t["symbol"] for t in ready}, set((saved or {}).get("symbols", []))
    if saved and saved["method"] == config.METHOD and have <= known <= {t["symbol"] for t in targets}:
        return saved
    if not ready:
        return saved
    rows: dict[str, list[dict]] = {k: [] for k in KEYS}
    for t in ready:
        for h in config.HORIZONS:
            for r in model.replay(closes[t["symbol"]], h):
                rows[f"{t['group']}:{h}"].append({"basis": r["basis"], "target": r["target"], **score.score_item(r, r["actual"])})
    since = f"{int(today[:4]) - config.REPLAY_RECENT_YEARS}{today[4:]}"
    return {"method": config.METHOD, "symbols": sorted(have), "madeOn": today, "recentSince": since,
            "summary": {k: score.summarize(v) for k, v in rows.items()},
            "recent": {k: score.summarize([r for r in v if r["basis"] >= since]) for k, v in rows.items()}}


def run(now: dt.datetime, final: bool = False, root: Path = config.ROOT, fetch=prices.fetch, cfg: dict | None = None) -> dict:
    now = now.astimezone(dt.timezone.utc)
    today, targets = now.date().isoformat(), (cfg or config.load())["targets"]
    store = root / "research" / "forecast"
    records = _load_records(store / "records")
    outcomes = read_json(store / "outcomes.json", {})

    symbols = {t["symbol"] for t in targets}
    # 명단에서 뺀 종목도 남은 예측을 채점해야 하므로 함께 조회한다.
    symbols |= {i["symbol"] for r in records for i in r["items"]
                if "|".join((i["basis"], i["symbol"], str(i["h"]), i["method"])) not in outcomes}
    closes = fetch(sorted(symbols), now)
    sessions = _sessions(targets, closes)

    outcomes = _score(records, outcomes, closes, sessions, today)
    done = [r for r in outcomes.values() if r["status"] == "complete" and r["method"] == config.METHOD]
    by_key = {k: [r for r in done if f"{r['group']}:{r['h']}" == k] for k in KEYS}
    live = {k: score.summarize(v) for k, v in by_key.items()}

    replay = _replay(read_json(store / "replay.json"), targets, closes, today)
    state = read_json(store / "calibration.json") or {"multipliers": {k: 1.0 for k in KEYS}, "checked": today, "history": []}
    state = calibrate.update(state, live, {k: [r["need"] for r in v if r["need"] is not None] for k, v in by_key.items()}, today)

    missed = read_json(store / "missed.json", [])
    monday, _ = record.week(now)
    for market in sorted({t["market"] for t in targets}):
        if not record.is_window(now) or any(r["market"] == market and r["basis"] >= monday for r in records):
            continue
        basis = record.choose_basis((sessions.get(market) or [None])[-1], now, final)
        made = basis and record.make_record(market, basis, now, [t for t in targets if t["market"] == market], closes, state["multipliers"])
        if made and made["items"]:
            if record.write_once(store / "records" / f"{basis}_{market}.json", made):
                records.append(made)
        elif final and not any(m["market"] == market and m["week"] == monday for m in missed):
            missed.append({"market": market, "week": monday, "reason": "그 주의 최신 종가를 받지 못함"})

    latest = [max((r for r in records if r["market"] == m), key=lambda r: r["basis"], default=None) for m in ("kr", "us")]
    latest = [r for r in latest if r]
    view = {"generatedAt": now.isoformat(timespec="seconds"), "method": config.METHOD, "noSignal": config.NO_SIGNAL,
            "basis": {r["market"]: {"date": r["basis"], "fridayMissing": r["fridayMissing"]} for r in latest},
            "items": [i for r in latest for i in r["items"]], "skipped": [s for r in latest for s in r["skipped"]],
            "live": live, "replay": (replay or {}).get("summary", {}), "replayRecent": (replay or {}).get("recent", {}),
            "unavailable": sum(r["status"] == "unavailable" for r in outcomes.values()),
            "bigMisses": sorted((r for r in done if r["bigMiss"]), key=lambda r: r["target"], reverse=True)[:30],
            "multipliers": state["multipliers"], "calibrationHistory": state["history"], "missed": missed}

    write_json(store / "outcomes.json", outcomes)
    write_json(store / "calibration.json", state, indent=1)
    write_json(store / "missed.json", missed, indent=1)
    if replay:
        write_json(store / "replay.json", replay, indent=1)
    write_json(root / "docs" / "research" / "forecast.json", view)
    return view


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--final", action="store_true", help="그 주의 마지막 시도(금요일 휴장이면 직전 종가로 기록)")
    ap.add_argument("--root", type=Path, default=config.ROOT)
    ap.add_argument("--now", help="시험용 실행 시각(ISO). 실제 저장소에는 쓸 수 없다")
    a = ap.parse_args()
    if a.now and a.root.resolve() == config.ROOT:
        ap.error("--now는 소급 기록을 막기 위해 --root와 함께만 쓸 수 있습니다")
    v = run(dt.datetime.fromisoformat(a.now) if a.now else dt.datetime.now(dt.timezone.utc), a.final, a.root)
    print(f"예측 {len(v['items'])}건 · 건너뜀 {len(v['skipped'])} · 기준일 {v['basis']} · 보정 {v['multipliers']}")
