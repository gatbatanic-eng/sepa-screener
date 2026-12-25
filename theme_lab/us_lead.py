"""미국 업종 선행표. 미국 업종 ETF의 60거래일 성과로 한국 테마 ETF를 줄 세우고, 그 뒤 성과를 따로 채점한다.
규칙은 US_LEAD.md에 고정돼 있다. 참고표이며 매수 신호가 아니다.
  python -m theme_lab.us_lead --urls            받을 주소 3개(셸에서는 막혀 있어 Firecrawl로 받는다)
  python -W ignore -m theme_lab.us_lead 파일...  계산하고 research/theme_lab/us_lead/ 에 저장, 시황에 넣을 글을 출력"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .data import OUT

DIR = OUT / "us_lead"
KST = timezone(timedelta(hours=9))
K200, SPY = "069500", "SPY"
# (한국 ETF, 한국 이름, 미국 ETF, 미국 이름, 과거 연결). 순서는 동점일 때의 우선순위다. 첫 기록 뒤 바꾸지 않는다.
PAIRS = [
    ("091160", "반도체", "SOXX", "반도체", .42), ("445290", "로봇", "BOTZ", "로봇·AI", .34), ("091170", "은행", "KBE", "은행", .24),
    ("449450", "방산", "ITA", "방산", .23), ("140700", "보험", "KIE", "보험", .21), ("091180", "자동차", "CARZ", "자동차", .19),
    ("434730", "원자력", "URA", "원자력", .19), ("140710", "운송", "IYT", "운송", .17), ("157490", "소프트웨어", "IGV", "소프트웨어", .16),
    ("139230", "중공업", "XLI", "산업재", .14), ("117460", "에너지화학", "XLB", "소재", .13), ("305720", "2차전지", "LIT", "2차전지", .11),
    ("102970", "증권", "IAI", "증권", .03), ("244580", "바이오", "XBI", "바이오", .01), ("117680", "철강", "SLX", "철강", -.01),
    ("300610", "게임", "ESPO", "게임", -.03), ("143860", "헬스케어", "XBI", "바이오", -.04), ("228800", "여행·레저", "PEJ", "여행·레저", -.10),
    ("117700", "건설", "PKB", "건설", -.12)]
CODES = [p[0] for p in PAIRS]
NAME = {p[0]: p[1] for p in PAIRS}
LOOK, HOLD, EDGE, WEAK, MIN_PAIRS = 60, 60, 6, .05, 17
HIGH, EXT, BURST, UP, DOWN, TRACK = 252, .08, 2.0, .15, -.08, 120
YAHOO = "https://query1.finance.yahoo.com/v8/finance/spark?symbols={}&range={}&interval=1d"
ETF_LIST = "https://finance.naver.com/api/sise/etfItemList.nhn"


def urls() -> list[str]:
    us = [SPY] + list(dict.fromkeys(p[2] for p in PAIRS))
    return [YAHOO.format(",".join(us), "1y"), YAHOO.format(",".join(c + ".KS" for c in [K200] + CODES), "2y"), ETF_LIST]


def load(paths: list[str]) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, tuple[float, float]]]:
    """받은 파일 → (미국 종가, 한국 종가, 한국 ETF별 (현재가, 거래대금 백만 원))."""
    us, kr, tv = {}, {}, {}
    for p in paths:
        t = Path(p).read_text(encoding="utf-8")
        try:
            t = json.loads(t)["markdown"]
        except (ValueError, KeyError, TypeError):
            pass
        if '"etfItemList"' in t:
            for m in re.finditer(r'\{[^{}]*"itemcode"[^{}]*\}', t):
                j = json.loads(m.group(0))
                if j["itemcode"] in NAME:
                    tv[j["itemcode"]] = (float(j["nowVal"]), float(j["amonut"]))
            continue
        for s, v in json.loads(t[t.index("{"):t.rindex("}") + 1]).items():
            if not isinstance(v, dict) or not v.get("close"):
                continue
            k = s.endswith(".KS")
            ix = pd.to_datetime(v["timestamp"], unit="s", utc=True).tz_convert("Asia/Seoul" if k else "America/New_York").tz_localize(None).normalize()
            x = pd.Series(v["close"], ix, dtype=float).dropna()
            (kr if k else us)[s[:6] if k else s] = x[~x.index.duplicated(keep="last")]
    f = lambda d: pd.DataFrame(d).sort_index() if d else pd.DataFrame()
    return f(us), f(kr), tv


def cut(px: pd.DataFrame, before: pd.Timestamp, need: int) -> pd.DataFrame:
    """before 전날까지만 쓴다(장중 값 제외). 마지막 날은 종가가 need개 이상 있어야 인정한다."""
    px = px[px.index < before]
    n = px.notna().sum(axis=1)
    if not (n >= need).any():
        raise ValueError("시세가 모자람")
    return px[:n[n >= need].index[-1]]


def fresh(px: pd.DataFrame, today: pd.Timestamp, what: str) -> None:
    if (today - px.index[-1]).days > 5:
        raise ValueError(f"{what} 시세가 오래됨: {px.index[-1].date()}")


def ranking(us: pd.DataFrame, kr: pd.DataFrame) -> list[dict]:
    """기준일(각 표의 마지막 날)의 순위. 미국 수익률은 SPY가 거래된 날로 60일을 센다."""
    u = us.loc[us[SPY].notna()].ffill(limit=3)
    if len(u) <= LOOK:
        raise ValueError("미국 시세가 60거래일보다 짧음")
    rel = (u.iloc[-1] / u.iloc[-1 - LOOK] - 1).sub(u[SPY].iloc[-1] / u[SPY].iloc[-1 - LOOK] - 1)
    k = kr.ffill(limit=5)
    kret = k.iloc[-1] / k.iloc[-1 - LOOK] - 1
    kret = kret.reindex(CODES) - kret.reindex(CODES).mean()
    hi = k.iloc[-1] / k.tail(HIGH).max()
    rows = [{"kr": c, "us": s, "rel": float(rel[s]), "kr60": float(kret[c]), "high": float(hi[c])}
            for c, _, s, _, _ in PAIRS if s in rel and pd.notna(rel[s]) and c in k and pd.notna(k[c].iloc[-1])]
    if len(rows) < MIN_PAIRS:
        raise ValueError(f"짝이 {len(rows)}개뿐이라 순위를 매기지 않음")
    rows.sort(key=lambda r: -r["rel"])                       # 안정 정렬: 동점이면 PAIRS 순서
    for i, r in enumerate(rows):
        r["rank"] = i + 1
        r["group"] = "top" if i < EDGE else "bottom" if i >= len(rows) - EDGE else "mid"
        r["rel"], r["kr60"], r["high"] = round(r["rel"] * 100, 1), round(r["kr60"] * 100, 1), round(r["high"] * 100)
    return rows


def entries(kr: pd.DataFrame, top: list[str]) -> list[dict]:
    """상위 테마 중 마지막 날에 60거래일 만의 첫 52주 신고가이고 20일 평균보다 8% 넘게 높지 않은 것."""
    out = []
    for c in top:
        x = kr[c].dropna()
        if len(x) < HIGH + LOOK or x.index[-1] != kr.index[-1]:
            continue
        hit = x >= x.rolling(HIGH).max()
        ext = x.iloc[-1] / x.tail(20).mean() - 1
        if hit.iloc[-1] and not hit.iloc[-1 - LOOK:-1].any() and ext <= EXT:
            out.append({"kr": c, "ext": round(ext * 100, 1)})
    return out


def add_value(hist: dict, tv: dict, kr: pd.DataFrame) -> dict:
    """거래대금이 있고 목록의 현재가가 마지막 종가와 대부분 같을 때만 그날 거래대금으로 적는다. 최근 60거래일만 남긴다."""
    last = kr.iloc[-1]
    same = [c for c, (v, a) in tv.items() if a > 0 and c in last and pd.notna(last[c]) and abs(v / last[c] - 1) < .001]
    if len(same) >= MIN_PAIRS:
        hist = hist | {str(kr.index[-1].date()): {c: round(tv[c][1]) for c in CODES if c in tv}}
    return dict(sorted(hist.items())[-60:])


def bursts(hist: dict, day: str) -> list[str] | None:
    """그날 거래대금을 받지 못했으면 None(없음이 아니라 확인하지 못함)."""
    if day not in hist or len(hist) < 40:
        return None
    v = pd.DataFrame(hist).T.sort_index()
    r = v.tail(5).mean() / v.mean()
    return [c for c in CODES if r.get(c, 0) > BURST]


def score(rec: dict, kr: pd.DataFrame) -> dict | None:
    """기록한 날의 한국 종가부터 60거래일. 아직 안 지났으면 None."""
    k = kr[[c for c in [K200] + CODES if c in kr]].ffill()
    w = k[k.index >= pd.Timestamp(rec["date"])]
    if len(w) <= HOLD:
        return None
    r = (w.iloc[HOLD] / w.iloc[0] - 1) * 100
    g = lambda n: float(r.reindex([x["kr"] for x in rec["rows"] if x["group"] == n]).mean())
    top, bot, ew, k2 = g("top"), g("bottom"), float(r.reindex(CODES).mean()), float(r.get(K200, np.nan))
    return {"start": str(w.index[0].date()), "end": str(w.index[HOLD].date()), "top": round(top, 1), "bottom": round(bot, 1),
            "spread": round(top - bot, 1), "vsAll": round(top - ew, 1), "vsK200": round(top - k2, 1)}


def track(e: dict, kr: pd.DataFrame) -> dict | None:
    """진입 조건 기록: 19개 평균 대비 +15%와 -8% 중 먼저 닿은 쪽(120거래일). 아직이면 None."""
    k = kr[[c for c in CODES if c in kr]].ffill()
    w = k[k.index >= pd.Timestamp(e["date"])]
    if len(w) < 2 or e["kr"] not in w:
        return None
    line = (w[e["kr"]] / w[e["kr"]].iloc[0]) / (w / w.iloc[0]).mean(axis=1)
    for d, v in line.iloc[1:TRACK + 1].items():
        if v >= 1 + UP or v <= 1 + DOWN:
            return {"result": "hit" if v >= 1 + UP else "stop", "end": str(d.date())}
    return {"result": "none", "end": str(line.index[TRACK].date())} if len(line) > TRACK else None


def independent(scores: list[dict]) -> list[float]:
    """서로 겹치지 않는 구간만 앞에서부터 고른다. 판정은 이것으로만 한다."""
    out, end = [], ""
    for s in sorted(scores, key=lambda s: s["start"]):
        if s["start"] >= end:
            out.append(s["spread"])
            end = s["end"]
    return out


def read(p: Path, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def write(p: Path, x) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(x, ensure_ascii=False, indent=1), encoding="utf-8")


def week(d: str) -> tuple[int, int]:
    return tuple(datetime.fromisoformat(d).isocalendar()[:2])


def run(us, kr, tv, now: datetime, root: Path = DIR) -> dict:
    today = pd.Timestamp(now.date())
    day = str(today.date())
    us, kr = cut(us, today, MIN_PAIRS), cut(kr, today, MIN_PAIRS)
    fresh(us, today, "미국"), fresh(kr, today, "한국")
    recs = [read(p, None) for p in sorted((root / "weeks").glob("*.json"))]
    new = not any(week(r["date"]) == week(day) for r in recs)
    if new:
        rec = {"date": day, "written": now.strftime("%H:%M"), "pilot": now.hour >= 9,
               "base": {"us": str(us.index[-1].date()), "kr": str(kr.index[-1].date())}, "rows": ranking(us, kr)}
        write(root / "weeks" / f"{day}.json", rec)
        recs.append(rec)
    cur = max(recs, key=lambda r: r["date"])
    top = [r["kr"] for r in cur["rows"] if r["group"] == "top"]
    state = read(root / "state.json", {"value": {}, "entries": [], "scores": {}})
    state["value"] = add_value(state["value"], tv, kr)
    base = str(kr.index[-1].date())
    seen = {(e["base"], e["kr"]) for e in state["entries"]}
    fired = [e | {"date": day, "base": base, "pilot": now.hour >= 9} for e in entries(kr, top) if (base, e["kr"]) not in seen]
    state["entries"] += fired
    for e in state["entries"]:
        if "done" not in e and (t := track(e, kr)):
            e["done"] = t
    for r in recs:
        if not r["pilot"] and r["date"] not in state["scores"] and (s := score(r, kr)):
            state["scores"][r["date"]] = s
    write(root / "state.json", state)
    return {"new": new, "week": cur, "fired": fired, "bursts": bursts(state["value"], base), "base": base, "state": state}


def report(x: dict) -> str:
    cur, st = x["week"], x["state"]
    us, weak = {p[2]: p[3] for p in PAIRS}, {p[0] for p in PAIRS if p[4] < WEAK}
    L = [f"새 주간 표: {'예' if x['new'] else '아니오(이번 주 표는 ' + cur['date'] + '에 저장)'}"
         + (" / 9시를 넘겨 저장해 성적에서 뺌" if x["new"] and cur["pilot"] else ""),
         f"기준: 미국 {cur['base']['us']}, 한국 {cur['base']['kr']} 종가", ""]
    if x["new"]:
        L += ["| 순위 | 미국 업종 | S&P500 대비 60일 (%p) | 한국 짝 | 한국 테마 평균 대비 60일 (%p) | 52주 고점 대비 가격 |", "| --- | --- | --- | --- | --- | --- |"]
        L += [f"| {r['rank']} | {us[r['us']]} | {r['rel']:+.1f} | {NAME[r['kr']]}{' (과거 연결 약함)' if r['kr'] in weak else ''} | {r['kr60']:+.1f} | {r['high']}% |"
              for r in cur["rows"] if r["group"] != "mid"] + [""]
    L.append("진입 조건을 새로 채운 상위 테마: " + (", ".join(f"{NAME[e['kr']]}(20일 평균보다 {e['ext']:+.1f}%)" for e in x["fired"]) or "없음"))
    L.append("관심 급증(매수 이유 아님): " + ("확인하지 못함" if x["bursts"] is None else ", ".join(NAME[c] for c in x["bursts"]) or "없음"))
    s = sorted(st["scores"].values(), key=lambda v: v["start"])
    ind = independent(s)
    L.append(f"채점 끝난 주 {len(s)}개, 겹치지 않는 구간 {len(ind)}개(판정은 14개부터)")
    if s:
        z = s[-1]
        L.append(f"최근 채점 {z['start']}~{z['end']}: 상위 {z['top']:+.1f}%, 하위 {z['bottom']:+.1f}%, 차이 {z['spread']:+.1f}%p, 전체 대비 {z['vsAll']:+.1f}%p, 코스피200 대비 {z['vsK200']:+.1f}%p")
        L.append(f"겹치지 않는 구간 평균 차이 {np.mean(ind):+.1f}%p")
    d = [e["done"]["result"] for e in st["entries"] if "done" in e and not e["pilot"]]
    L.append(f"진입 조건 기록 {len(st['entries'])}건, 끝난 것 {len(d)}건 중 +15% 먼저 {d.count('hit')}건")
    return "\n".join(L)


def main(argv: list[str]) -> None:
    if argv == ["--urls"]:
        print("\n".join(urls()))
        return
    try:
        x = run(*load(argv), datetime.now(KST))
    except ValueError as e:
        sys.exit(f"선행표를 만들지 못함: {e}")
    print(report(x))


if __name__ == "__main__":
    main(sys.argv[1:])
