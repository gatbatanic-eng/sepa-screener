"""아침 시황용 테마 요약과 가설 채점. (python -m theme_lab.daily)
저장소에 매일 쌓이는 세파 스냅샷(research/snapshots)만 쓴다. 외부 접속이 필요 없다.
단계 규칙은 stages.py의 고정 규칙을 그대로 부른다. RS와 20일 변화는 스냅샷의 rsScore·rsChange20d(RS v2)를 쓴다.
단계는 매수 신호가 아니라 관찰 목록이다(5년 검증 판정: 시황 정리용).

가설 기록: research/theme_lab/briefs/YYYY-MM-DD.json
  {"date": 작성일(KST), "base": {"kr": 기준 거래일, "us": 기준 거래일}, "written": "HH:MM", "pilot": true/false,
   "calls": [{"market": "kr", "theme": "로봇", "dir": "up|down", "source": "news|stage|both", "reason": "...", "wrongIf": "..."}], "stageOnly": {"kr": [...], "us": [...]}}
채점(가설을 쓴 뒤 바꾸지 않는다): 기준일 다음 거래일을 D1이라 할 때
  day1 = D1 하루의 (테마 평균 - 전체 종목 평균), 밤사이 갭 포함. after5 = D1 종가부터 5거래일의 같은 차이. after5가 실제로 따라 살 수 있었던 성과다.
  dir이 down이면 부호를 뒤집어 맞힌 것으로 센다. pilot(장이 열린 뒤 쓴 시범판)은 집계에서 뺀다.
  stageOnly는 뉴스를 보지 않고 규칙만으로 뽑은 싹 테마이며, calls와 비교하는 대조군이다."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .data import OUT, ROOT, load_map_all
from .stages import ACCEL, MIN_MEMBERS, MIN_TV, NO_THEME, STAGES, theme_stages

SERIES = "406db561327735b34334"
BRIEFS = OUT / "briefs"


def load_days(market: str, root: Path = ROOT) -> dict[str, pd.DataFrame]:
    """날짜별 세파 스냅샷. 같은 날 여러 번 수집됐으면 종가가 가장 많이 채워진 것(같으면 늦은 것)."""
    best: dict[str, tuple] = {}
    for p in sorted((root / "research" / "snapshots" / market).glob("*.json.gz")):
        j = json.loads(gzip.open(p).read())
        if j.get("strategySeriesId") != SERIES:
            continue
        rows = [r for r in j["rows"] if r.get("close") is not None and r.get("priceAsOf", p.name[:10]) == p.name[:10]]
        key = (len(rows), j.get("recordedAt") or "")
        if len(rows) >= 0.8 * max(len(j["rows"]), 1) and (p.name[:10] not in best or key > best[p.name[:10]][0]):
            best[p.name[:10]] = (key, pd.DataFrame(rows).drop_duplicates("code").set_index("code"))
    return {d: v[1] for d, v in sorted(best.items())}


def panel(days: dict[str, pd.DataFrame], market: str) -> dict:
    num = lambda c: pd.DataFrame({d: pd.to_numeric(f[c], errors="coerce") for d, f in days.items() if c in f}).T.pipe(lambda x: x.set_axis(pd.DatetimeIndex(x.index)))
    close, chg = num("close"), num("changePct")
    ret = close.pct_change(fill_method=None)                                       # 빠진 거래일이 있으면 그 사이를 합친 수익률
    cap = 0.31 if market == "kr" else 0.60
    ret = ret.where(ret.abs() <= cap, chg)                                         # 분할 등은 스냅샷의 등락률을 쓴다
    ret.iloc[0] = chg.iloc[0]
    tv = close * num("volume")
    rs, d20 = num("rsScore"), num("rsChange20d")
    valid = rs.notna() & (tv.rolling(20, min_periods=10).mean() >= MIN_TV[market])
    px = (1 + ret.fillna(0)).cumprod()
    return {"ret": ret, "rs": rs.where(valid), "chg": d20.where(valid), "valid": valid, "tv5": tv.rolling(5, min_periods=3).mean(),
            "tv60": tv.rolling(60, min_periods=30).mean(), "ret20": px / px.shift(20) - 1, "tv": tv}


def summary(market: str, tm: pd.DataFrame, days: dict[str, pd.DataFrame]) -> dict:
    d = panel(days, market)
    sub = tm[tm["market"] == market].set_index("code")
    label = sub["theme"].replace(NO_THEME, "")
    st = theme_stages(d, label)
    ret, last = d["ret"], d["ret"].index[-1]
    c5 = (1 + ret.tail(5).fillna(0)).prod() - 1
    c20 = d["ret20"].iloc[-1]
    ok = ret.iloc[-1].notna()
    base = {"d1": ret.iloc[-1].mean(), "d5": c5[ok].mean(), "d20": c20[ok].mean()}
    rows = []
    for t in st["LEAD"].columns:
        m = [c for c in label.index[label == t] if c in ret.columns and ok.get(c, False)]
        if len(m) < 3:
            continue
        one = ret.iloc[-1][m].sort_values(ascending=False)
        since = {}
        for s in STAGES:
            f = st[s][t].to_numpy(bool)
            n = 0
            while n < len(f) and f[-1 - n]:
                n += 1
            since[s] = n
        rs, ch = d["rs"].iloc[-1][m], d["chg"].iloc[-1][m]
        both = rs.notna() & ch.notna()
        rows.append({"theme": t, "group": sub.loc[m[0], "group"], "n": len(m), "judged": int(both.sum()) >= MIN_MEMBERS,
                     "d1": pct(one.mean()), "d5": pct(c5[m].mean()), "d20": pct(c20[m].mean()), "up": round(float((one > 0).mean()) * 100),
                     "rs": num1(rs[both].median()), "rsChg": num1(rs[both].median() - (rs - ch)[both].median()), "accel": round(float((ch[both] >= ACCEL).mean()) * 100) if both.any() else None,
                     "tvRatio": num1(d["tv5"].iloc[-1][m].sum() / d["tv60"].iloc[-1][m].sum(), 2), "stage": [s for s in STAGES if since[s]], "days": {s: n for s, n in since.items() if n},
                     "top": [[sub.loc[c, "name"], pct(v)] for c, v in one.head(3).items()], "low": [[sub.loc[c, "name"], pct(v)] for c, v in one.tail(1).items()]})
    b = ret.iloc[-1].dropna()
    big = b.sort_values(ascending=False)
    nm = lambda c: [sub["name"].get(c, c), sub["theme"].get(c, ""), pct(b[c]), num1(d["tv"].iloc[-1][c] / d["tv60"].iloc[-1][c], 1)]
    liquid = [c for c in big.index if d["tv5"].iloc[-1].get(c, 0) >= MIN_TV[market] * 4]
    return {"session": str(last.date()), "prev": str(ret.index[-2].date()), "stocks": int(len(b)), "up": int((b > 0).sum()), "down": int((b < 0).sum()), "median": pct(b.median()),
            "avg": {k: pct(v) for k, v in base.items()}, "themes": rows, "gainers": [nm(c) for c in liquid[:15]], "losers": [nm(c) for c in liquid[::-1][:10]],
            "stageHistory": {s: {str(i.date()): [t for t in st[s].columns if st[s].at[i, t]] for i in st[s].index[-10:]} for s in ("SPROUT", "SPREAD", "LEAD")}}


pct = lambda v: None if v is None or not np.isfinite(v) else round(float(v) * 100, 2)
num1 = lambda v, k=1: None if v is None or not np.isfinite(v) else round(float(v), k)


def score_call(ret: pd.DataFrame, members: list[str], base: str) -> dict:
    """기준일 다음 거래일 하루(day1)와 그 종가 이후 5거래일(after5)의 전체 평균 대비 초과수익(%)."""
    after = ret[ret.index > pd.Timestamp(base)]
    m = [c for c in members if c in ret.columns]
    out = {"day1": None, "after5": None, "sessions": int(len(after))}
    if len(after) >= 1 and m:
        out["day1"] = pct(after.iloc[0][m].mean() - after.iloc[0].mean())
    if len(after) >= 6 and m:
        w = after.iloc[1:6]
        full = w.columns[w.notna().all()]
        c = (1 + w[full]).prod() - 1
        out["after5"] = pct(c[[x for x in m if x in full]].mean() - c.mean())
    return out


def scoreboard(rets: dict[str, pd.DataFrame], tm: pd.DataFrame, briefs: list[dict]) -> dict:
    mem = {(k[0], k[1]): list(g["code"]) for k, g in tm.groupby(["market", "theme"])}
    rows = []
    for b in briefs:
        items = [(c["market"], c["theme"], "call", c.get("source"), c.get("dir", "up")) for c in b.get("calls", [])]
        items += [(mk, t, "stageOnly", None, "up") for mk, ts in b.get("stageOnly", {}).items() for t in ts]
        for mk, t, kind, src, way in items:
            if way not in ("up", "down"):
                raise ValueError(f"방향이 잘못됨: {way}")
            if (mk, t) not in mem:
                raise ValueError(f"분류표에 없는 테마: {mk} {t}")
            rows.append({"date": b["date"], "market": mk, "theme": t, "kind": kind, "source": src, "dir": way, "pilot": bool(b.get("pilot")), **score_call(rets[mk], mem[(mk, t)], b["base"][mk])})
    agg = {}
    for kind in ("call", "stageOnly"):
        x = [r for r in rows if r["kind"] == kind and not r["pilot"]]
        agg[kind] = {k: {"n": len(v), "hitPct": round(100 * float(np.mean([y > 0 for y in v]))) if v else None, "mean": round(float(np.mean(v)), 2) if v else None}
                     for k in ("day1", "after5") for v in [[r[k] * (1 if r["dir"] == "up" else -1) for r in x if r[k] is not None]]}
    return {"rows": rows, "summary": agg}


def main() -> None:
    tm = load_map_all()
    out, rets = {}, {}
    for m in ("us", "kr"):
        days = load_days(m)
        out[m] = summary(m, tm, days)
        rets[m] = panel(days, m)["ret"]
    briefs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(BRIEFS.glob("*.json"))]
    out["scores"] = scoreboard(rets, tm, briefs)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "daily.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for m in ("us", "kr"):
        s = out[m]
        print(f"== {m} {s['session']} (직전 {s['prev']}) 상승 {s['up']} 하락 {s['down']} 중앙 {s['median']}% 평균 {s['avg']}")
        for r in sorted(s["themes"], key=lambda r: -(r["d1"] or 0)):
            print(f"{r['theme']}|n{r['n']}|1일 {r['d1']}|5일 {r['d5']}|20일 {r['d20']}|상승 {r['up']}%|RS {r['rs']}({r['rsChg']})|거래 {r['tvRatio']}|{r['days']}|{r['top']}")
        print("gainers", s["gainers"]), print("losers", s["losers"]), print("history", s["stageHistory"])
    print("scores", out["scores"]["summary"])


if __name__ == "__main__":
    main()
