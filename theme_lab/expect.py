"""기대값 표: 지금과 비슷했던 종목이 20거래일 뒤 어떻게 됐는지. (theme_lab.review 실행 때 함께 계산)
방법과 합격 기준은 2026-12-22, 결과를 보기 전에 고정했다.

대상: 세파 8/8 통과(TREND) 종목·일, 2022-01-03부터. 진입은 다음 거래일 종가. '시장'은 같은 날 대상 종목 전체 평균(생존편향이 양쪽에 똑같이 들어가 상쇄된다).
미국은 S&P500 편입일 이후 구간만 쓴다. 한국은 과거 구성 자료가 없어 현재 종목이다.
1) 상황표: 지수 200일선 위/아래 x 테마(주도/싹/그 밖) x 52주 고점까지 5% 이내/밖 = 12칸. 칸 평균은 표본이 적을수록 전체 TREND 평균 쪽으로 당긴다
   (무게 = 겹치지 않는 구간 수 / (구간 수 + 12)). 날짜별 평균을 한 관측치로 본다.
2) 보통 범위: (실제 20일 수익률) / (그 종목의 최근 60일 일간 변동성 x sqrt(20))의 분위수를 구해 종목마다 자기 변동성을 곱한다.
3) 순위 점수: RS, RS 변화, 고점 거리, 거래 증가, 변동성, 테마 강도, 테마 변화의 그날 백분위로 초과수익 백분위를 맞히는 능형 회귀. 해마다 그 전 자료로만 학습(2023년부터 시험).
합격
  E1 상황표: 2022~2024로 만든 기대값이 0보다 큰 칸의 2025년 이후 초과수익 평균 95% 하한 > 0
  E2 보통 범위: 2025년 이후 실제값이 25~75% 범위에 45~55%, 10~90% 범위에 75~85% 들어감
  E3 순위 점수: 시험 구간에서 TREND 안 점수 상위 1/3 - 하위 1/3 초과수익 차이의 95% 하한 > 0
합격하지 못한 것은 화면에서 '참고'로만 쓰고 예측이라고 부르지 않는다."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from .data import OUT, load_prices
from .stages import EVAL_START, NO_THEME, _by, boot_ci, prepare, theme_stages

H, K0, LAMBDA = 20, 12, 50.0
SPLIT = 2024
Q = (10, 25, 50, 75, 90)
FEATURES = ("rs", "rsChange", "high", "turnover", "vol", "themeRs", "themeChange")


def features(d: dict, label: pd.Series) -> dict:
    lab = label.reindex(d["rs"].columns).fillna("")
    names = sorted(x for x in set(lab) if x)
    st = theme_stages(d, label)
    px = d["px"]
    cell = {s: pd.DataFrame({c: st[s][lab[c]] if lab[c] in st[s] else False for c in px.columns}, index=px.index).astype(bool) for s in ("LEAD", "SPROUT")}
    th = _by(d["rs"], lab.to_numpy(), names, "nanmedian")
    tc = _by(d["chg"], lab.to_numpy(), names, "nanmedian")
    spread = lambda t: pd.DataFrame({c: t[lab[c]] if lab[c] in t else np.nan for c in px.columns}, index=px.index)
    vol = d["ret"].rolling(60, min_periods=40).std()
    high = px / px.rolling(252, min_periods=240).max() - 1
    return {"lead": cell["LEAD"], "sprout": cell["SPROUT"], "high": high, "vol": vol,
            "x": {"rs": d["rs"], "rsChange": d["chg"], "high": high, "turnover": d["tv5"] / d["tv60"], "vol": vol, "themeRs": spread(th), "themeChange": spread(tc)}}


def cell_ids(d: dict, f: dict) -> np.ndarray:
    up = (d["idx"] > d["idx"].rolling(200).mean()).to_numpy()[:, None]
    theme = np.where(f["lead"], 0, np.where(f["sprout"], 1, 2))
    return (np.where(up, 0, 6) + theme * 2 + np.where(f["high"].to_numpy(float) >= -0.05, 0, 1)).astype(int)


CELLS = [f"{a}|{b}|{c}" for a in ("상승장", "하락장") for b in ("주도 테마", "싹 테마", "그 밖") for c in ("고점 5% 이내", "고점과 거리")]


def day_mean(v: np.ndarray, m: np.ndarray) -> np.ndarray:
    use = m & np.isfinite(v)
    n = use.sum(1)
    return np.where(n > 0, np.where(use, v, 0).sum(1) / np.maximum(n, 1), np.nan)


def table(ex: np.ndarray, raw: np.ndarray, pool: np.ndarray, cid: np.ndarray, days: np.ndarray) -> dict:
    all_day = day_mean(ex, pool & days[:, None])
    parent = float(np.nanmean(all_day))
    out = {"parent": {"excess": parent, "ci": boot_ci(np.where(days, all_day, np.nan)[days], H), "win": float((ex[pool & days[:, None] & np.isfinite(ex)] > 0).mean())}, "cells": {}}
    for i, name in enumerate(CELLS):
        m = pool & (cid == i) & days[:, None] & np.isfinite(ex)
        x = day_mean(ex, m)
        n = int(np.isfinite(x).sum())
        eff = len(np.unique(np.flatnonzero(np.isfinite(x)) // H)) if n else 0
        w = eff / (eff + K0)
        out["cells"][name] = {"stockDays": int(m.sum()), "days": n, "blocks": eff, "raw": float(np.nanmean(x)) if n else None,
                              "excess": w * float(np.nanmean(x)) + (1 - w) * parent if n else parent, "win": float((ex[m] > 0).mean()) if m.any() else None,
                              "abs": float(np.nanmean(day_mean(raw, m))) if n else None, "ci": boot_ci(x[days], H)}
    return out


def ranks(f: dict, valid: np.ndarray) -> np.ndarray:
    out = [f["x"][k].where(pd.DataFrame(valid, f["x"][k].index, f["x"][k].columns)).rank(axis=1, pct=True).fillna(0.5).to_numpy(float) - 0.5 for k in FEATURES]
    return np.stack(out, axis=2)


def fit(x: np.ndarray, y: np.ndarray, m: np.ndarray) -> np.ndarray:
    a, b = x[m], y[m]
    n = len(a) / 10000
    return np.linalg.solve(a.T @ a / len(a) + LAMBDA / 1e4 / max(n, 1e-9) * np.eye(a.shape[1]), a.T @ b / len(a))


def run(market: str, tm: pd.DataFrame) -> dict:
    close, tv, idx = load_prices(market, tm)
    d = prepare(close, tv, idx, market)
    if market == "us":
        from .supplement import members_only
        d = members_only(d)
    label = tm[tm["market"] == market].set_index("code")["theme"].replace(NO_THEME, "")
    f = features(d, label)
    raw = d["fwd"][H].to_numpy(float)
    allm = (d["rs"].notna() & d["chg"].notna()).to_numpy()
    ex = raw - day_mean(raw, allm)[:, None]
    pool = d["trend"].to_numpy(bool) & allm
    dates = d["rs"].index
    year = np.asarray(dates.year)
    ev = np.asarray(dates >= EVAL_START)
    cid = cell_ids(d, f)
    full = table(ex, raw, pool, cid, ev)
    train, test = ev & (year <= SPLIT), ev & (year > SPLIT)
    # 앞 구간 진입의 20일 수익이 뒤 구간과 겹치지 않게 경계 전 21거래일은 학습에서 뺀다
    train[np.flatnonzero(train)[-(H + 1):]] = False
    past = table(ex, raw, pool, cid, train)
    good = [i for i, n in enumerate(CELLS) if past["cells"][n]["excess"] > 0]
    bad = [i for i in range(len(CELLS)) if i not in good]
    r = lambda idx_: day_mean(ex, pool & np.isin(cid, idx_))[test]
    e1 = {"goodCells": [CELLS[i] for i in good], "mean": pct(np.nanmean(r(good))) if good else None, "ci": boot_ci(r(good), H) if good else None,
          "otherMean": pct(np.nanmean(r(bad))) if bad and np.isfinite(r(bad)).any() else None,
          "pairs": {n: [pct(past["cells"][n]["excess"]), pct(np.nanmean(r([i]))) if np.isfinite(r([i])).any() else None] for i, n in enumerate(CELLS)}}
    e1["pass"] = bool(e1["ci"] and e1["ci"][0] > 0)
    # 보통 범위
    z = raw / (f["vol"].to_numpy(float) * np.sqrt(H))
    qs = lambda days: np.nanpercentile(z[pool & days[:, None]], Q)
    a, t = qs(train), z[pool & test[:, None]]
    t = t[np.isfinite(t)]
    e2 = {"inMid": round(float(((t >= a[1]) & (t <= a[3])).mean()) * 100, 1), "inWide": round(float(((t >= a[0]) & (t <= a[4])).mean()) * 100, 1)}
    e2["pass"] = 45 <= e2["inMid"] <= 55 and 75 <= e2["inWide"] <= 85
    # 순위 점수
    x = ranks(f, allm)
    y = pd.DataFrame(np.where(allm, ex, np.nan)).rank(axis=1, pct=True).to_numpy(float) - 0.5
    ok = allm & np.isfinite(y)
    score = np.full(ex.shape, np.nan)
    for yr in range(2023, year.max() + 1):
        first = np.flatnonzero(year == yr)[0]
        m = ok & (np.arange(len(year)) < first - H - 1)[:, None] & np.asarray(dates >= "2021-10-01")[:, None]
        w = fit(x, y, m)
        score[year == yr] = x[year == yr] @ w
    tv_days = ev & (year >= 2023)
    rk = pd.DataFrame(np.where(pool, score, np.nan)).rank(axis=1, pct=True).to_numpy(float)
    enough = (pool.sum(1) >= 9)[:, None]
    hi, lo = day_mean(ex, pool & enough & (rk > 2 / 3)), day_mean(ex, pool & enough & (rk <= 1 / 3))
    ic = pd.DataFrame(np.where(ok, score, np.nan)).corrwith(pd.DataFrame(np.where(ok, y, np.nan)), axis=1, method="pearson").to_numpy()
    e3 = {"top": pct(np.nanmean(hi[tv_days])), "topCi": boot_ci(hi[tv_days], H), "bottom": pct(np.nanmean(lo[tv_days])), "diff": pct(np.nanmean((hi - lo)[tv_days])), "ci": boot_ci((hi - lo)[tv_days], H),
          "years": {int(v): pct(np.nanmean((hi - lo)[year == v])) for v in range(2023, year.max() + 1)}, "ic": round(float(np.nanmean(ic[tv_days])), 4)}
    e3["pass"] = bool(e3["ci"] and e3["ci"][0] > 0)
    w = fit(x, y, ok & np.asarray(dates >= "2021-10-01")[:, None])
    up = (d["idx"] > d["idx"].rolling(200).mean()).to_numpy()
    ix = (d["idx"].shift(-1 - H) / d["idx"].shift(-1) - 1).to_numpy(float)
    reg = {n: {"index20": pct(np.nanmean(ix[ev & s])), "indexWin": round(float((ix[ev & s & np.isfinite(ix)] > 0).mean()) * 100), "days": int((ev & s).sum())} for n, s in (("상승장", up), ("하락장", ~up))}
    fmt = lambda t_: {"parent": {"excess": pct(t_["parent"]["excess"]), "ci": t_["parent"]["ci"], "win": round(t_["parent"]["win"] * 100)},
                      "cells": {n: {**{k: v[k] for k in ("stockDays", "days", "blocks", "ci")}, "raw": pct(v["raw"]), "excess": pct(v["excess"]), "abs": pct(v["abs"]), "win": round(v["win"] * 100) if v["win"] is not None else None} for n, v in t_["cells"].items()}}
    return {"to": str(dates[-1].date()), "table": fmt(full), "rangeZ": {str(q): round(float(v), 3) for q, v in zip(Q, qs(ev))}, "weights": dict(zip(FEATURES, [round(float(v), 4) for v in w])),
            "regime": reg, "E1": e1, "E2": e2, "E3": e3}


def pct(v):
    return None if v is None or not np.isfinite(v) else round(float(v) * 100, 2)


def main(tm: pd.DataFrame) -> None:
    res = {"rulesFrozen": "2026-12-22", "horizon": H, "markets": {m: run(m, tm) for m in ("kr", "us")}}
    (OUT / "expect.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
