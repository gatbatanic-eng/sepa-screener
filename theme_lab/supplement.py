"""테마 단계 검증의 보충 점검. 본 검증(stages.py) 결과를 본 뒤에 만든 탐색용이다. 사전 판정을 바꾸지 않는다.
1) 미국을 S&P500 편입일 이후 구간만으로 다시 계산(나중에 편입된 종목 효과 제거) 2) 테마 하나씩 뺀 결과 3) 큰 상승을 얼마나 일찍 잡는지.
큰 상승: 테마 동일가중 지수 ÷ 전체 동일가중 지수가 저점에서 고점까지 한국 25%·미국 15% 이상 오른 구간(되돌림 한국 12%·미국 8%면 구간 종료)."""
from __future__ import annotations

import csv
import json

import numpy as np
import pandas as pd

from .data import OUT, ROOT, load_prices
from .stages import EVAL_START, NO_THEME, STAGES, daily_mean, evaluate, pick_masks, prepare, theme_stages

GAIN, REV = {"kr": 0.25, "us": 0.15}, {"kr": 0.12, "us": 0.08}
MEMBERS = ROOT / "research" / "leader_backtest" / "sp500_members.csv"


def upswings(e: np.ndarray, gain: float, rev: float) -> list[tuple[int, int]]:
    """(저점, 고점) 위치. 고점에서 rev 이상 밀리면 한 구간이 끝난다."""
    out, lo, hi = [], 0, 0
    for i in range(1, len(e)):
        if e[i] > e[hi]:
            hi = i
        elif e[i] <= e[hi] * (1 - rev):
            if e[hi] / e[lo] - 1 >= gain:
                out.append((lo, hi))
            lo = hi = i
        elif e[i] < e[lo]:
            lo = hi = i
    if e[hi] / e[lo] - 1 >= gain:
        out.append((lo, hi))
    return out


def timing(d: dict, label: pd.Series, market: str) -> dict:
    st = theme_stages(d, label)
    ev = np.asarray(d["rs"].index >= EVAL_START)
    r = d["ret"].where(d["valid"])
    base = r.mean(axis=1).fillna(0)
    lab = label.reindex(r.columns).fillna("")
    runs, res = 0, {s: {"days": [], "left": []} for s in STAGES}
    for t in st["LEAD"].columns:
        rel = ((1 + r[lab.index[lab == t]].mean(axis=1).fillna(0)) / (1 + base)).cumprod().to_numpy()[ev]
        for lo, hi in upswings(rel, GAIN[market], REV[market]):
            runs += 1
            for s in STAGES:
                on = np.flatnonzero(st[s][t].to_numpy(bool)[ev][lo:hi + 1])
                if len(on):
                    k = min(lo + on[0] + 1, hi)                      # 신호 다음 날 종가 진입
                    res[s]["days"].append(int(on[0]))
                    res[s]["left"].append(float((rel[hi] - rel[k]) / (rel[hi] - rel[lo])))
    return {"runs": runs, **{s: {"hitPct": round(100 * len(v["days"]) / max(runs, 1), 1),
                                 "medianDaysAfterLow": float(np.median(v["days"])) if v["days"] else None,
                                 "medianLeftPct": round(100 * float(np.median(v["left"])), 1) if v["left"] else None} for s, v in res.items()}}


def by_theme(d: dict, label: pd.Series) -> dict:
    st = theme_stages(d, label)
    masks = pick_masks(d, label, st)
    ev = np.asarray(d["rs"].index >= EVAL_START)
    lab = label.reindex(d["rs"].columns).fillna("").to_numpy()
    f = d["fwd"][20].to_numpy(float)[ev]
    base = daily_mean(f, (d["rs"].notna() & d["chg"].notna()).to_numpy()[ev], None)
    out = {}
    for s in ("SPROUT", "SPREAD", "LEAD"):
        m, row = masks[f"{s}/ALL"][ev], {}
        for t in st[s].columns:
            days = int(st[s][t].to_numpy(bool)[ev].sum())
            if days < 20:
                continue
            m2 = m.copy()
            m2[:, lab == t] = False
            row[t] = {"days": days, "own": round(float(np.nanmean(daily_mean(f, m & (lab == t), None) - base)) * 100, 2),
                      "without": round(float(np.nanmean(daily_mean(f, m2, lab) - base)) * 100, 2)}
        out[s] = dict(sorted(row.items(), key=lambda kv: -kv[1]["days"]))
    return out


def slim(e: dict) -> dict:
    keep = ("SPROUT/ALL", "SPREAD/ALL", "LEAD/ALL", "SPROUT/ACC3", "LEAD/RS3", "FADE/ALL", "TREND")
    return {"signals": {k: {h: {a: e["signals"][k][h].get(a) for a in ("mean", "ci", "years", "above200", "below200")} for h in (20, 60)} for k in keep},
            "pairs": {k: {a: v[20].get(a) for a in ("mean", "ci")} for k, v in e["pairs"].items()}, "portfolio": e["portfolio"]}


def members_only(d: dict) -> dict:
    """RS 순위는 그대로 두고, 편입 전 종목을 테마 지표·선택·전체 평균에서 모두 뺀다."""
    with open(MEMBERS, encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    head = [h.lower() for h in rows[0]]
    c0 = next(i for i, h in enumerate(head) if h in ("symbol", "code", "ticker"))
    c1 = next(i for i, h in enumerate(head) if "add" in h or "date" in h)
    add = {r[c0].replace(".", "-"): pd.to_datetime(r[c1], errors="coerce") for r in rows[1:]}
    ix = d["rs"].index
    ok = pd.DataFrame({c: (ix >= add[c]) if pd.notna(add.get(c, pd.NaT)) else np.zeros(len(ix), bool) for c in d["rs"].columns}, index=ix)
    out = dict(d)
    for k in ("rs", "chg", "ret20"):
        out[k] = d[k].where(ok)
    out["valid"], out["trend"] = d["valid"] & ok, d["trend"] & ok
    out["fwd"] = {h: v.where(ok) for h, v in d["fwd"].items()}
    return out


def run_all(tm: pd.DataFrame) -> None:
    res = {}
    now = pd.Timestamp.now("Asia/Seoul")
    for m in ("kr", "us"):
        close, tv, idx = load_prices(m, tm)
        n = len(close)
        if m == "kr" and close.index[-1].date() == now.date() and now.hour < 16:      # 장중 값
            n -= 1
        while close.iloc[n - 1].notna().mean() < 0.8:                                # 시세가 덜 들어온 날
            n -= 1
        close, tv, idx = close.iloc[:n], tv.iloc[:n], idx.iloc[:n]
        label = tm[tm["market"] == m].set_index("code")["theme"].replace(NO_THEME, "")
        d = prepare(close, tv, idx, m)
        st = theme_stages(d, label)
        res[m] = {"timing": timing(d, label, m), "byTheme": by_theme(d, label),
                  "latest": {"date": str(close.index[-1].date()), **{s: [t for t in st[s].columns if bool(st[s][t].iloc[-1])] for s in STAGES}}}
        if m == "us":
            d2 = members_only(d)
            res[m]["membersOnly"] = slim(evaluate(d2, label, m))
            res[m]["membersTiming"], res[m]["membersByTheme"] = timing(d2, label, m), by_theme(d2, label)["LEAD"]
    (OUT / "supplement.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
