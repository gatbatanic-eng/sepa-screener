"""과거 자료로 지속성 등급표를 만든다.  python -m leaders.validate  (자료: 2022년까지만)"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from . import engine as E
from .collect import DATA, DEV_END, HERE

OUT = HERE / "results"


def table(P, score, start, tag, ok=None, demote=False, **kw):
    rows = []
    sig = {k: P / P.shift(n) - 1 for k, n in E.LB.items()} | {"지속점수": score}
    for sn, s in sig.items():
        for hn, h in E.LB.items():
            r = E.evaluate(s, P, h, start, ok=ok, **kw)
            rows.append({**tag, "순위기준": sn, "다음": hn, **(r or {}), "등급": E.grade(r, demote)})
    return rows


def french(which):
    d = pd.read_pickle(DATA / f"{which}.pkl").loc["1988":]
    P = (1 + d.fillna(0)).cumprod().where(d.notna())
    lev = "섹터" if which == "us_ind12" else "산업"
    return table(P, E.group_score(P), "1990-01-01", {"시장": "미국", "단위": lev, "자료": "프렌치(상폐 포함)"}, n_top=3 if lev == "섹터" else None)


def market(m):
    px = pd.read_pickle(DATA / f"px_{m}_dev.pkl"); assert px["adj"].index.max() <= DEV_END
    A, r, ok, u, bad = E.prepare(px, pd.read_csv(DATA / f"uni_{m}.csv"), m)
    start = {"us": "2000-01-01", "kr": "2003-01-01"}[m]; tag = {"시장": {"us": "미국", "kr": "한국"}[m], "자료": "현재 종목(생존 편향)"}
    print(m, A.shape, "오류로 뺀 일수익", bad, "채점 대상 종목수", ok.loc[start:].sum(axis=1).iloc[[0, len(ok.loc[start:]) // 2, -1]].tolist(), flush=True)
    rows, sc = [], None
    for lev, col in (("섹터", "sector"), ("산업", "industry")):
        g = E.group_index(r, E.members(list(A), u[col].to_numpy()), ok); s = E.group_score(g)
        rows += table(g, s, start, {**tag, "단위": lev}, demote=m == "kr", n_top=3 if lev == "섹터" else None)
        if lev == "산업":
            sc = s
    rows += table(A, E.stock_score(A, sc, u["industry"].to_dict(), ok), start, {**tag, "단위": "종목"}, ok=ok, demote=m == "kr", min_n=50)
    return rows


def deciles():
    """프렌치 종목 10분위(상장폐지 포함), 1990~2022 월간: 상위-전체평균, 상위-하위."""
    out = []
    for k, n in (("us_mom", "12-2개월 모멘텀"), ("us_rev", "최근 1개월"), ("us_long", "60-13개월")):
        d = pd.read_pickle(DATA / f"{k}.pkl").loc["1990":]
        for nm, x in (("상위-평균", d.iloc[:, -1] - d.mean(axis=1)), ("상위-하위", d.iloc[:, -1] - d.iloc[:, 0])):
            m = len(x) // 2; out.append({"기준": n, "비교": nm, "월초과": x.mean(), "t": E.nw_t(x, 1), "앞절반": x[:m].mean(), "뒤절반": x[m:].mean(), "이긴 달": (x > 0).mean()})
    return pd.DataFrame(out)


def run():
    with ProcessPoolExecutor(4) as ex:
        fs = [ex.submit(french, "us_ind12"), ex.submit(french, "us_ind49"), ex.submit(market, "us"), ex.submit(market, "kr")]
        R = pd.DataFrame(sum((f.result() for f in fs), []))
    OUT.mkdir(exist_ok=True)
    R.to_csv(OUT / "persistence.csv", index=False, encoding="utf-8-sig", float_format="%.5g")
    D = deciles(); D.to_csv(OUT / "french_deciles.csv", index=False, encoding="utf-8-sig", float_format="%.5g")
    return R, D


if __name__ == "__main__":
    R, D = run(); o = list(E.LB)
    for (a, b, c), g in R.groupby(["시장", "단위", "자료"], sort=False):
        g = g.assign(v=[f"{x * 100:+.2f}% t{t:+.1f} {h:.0%} {z}" if x == x else z for x, t, h, z in zip(g["초과수익"], g["t"], g["적중률"], g["등급"])])
        print(f"\n[{a} {b} | {c}] 칸 = 상위 그룹의 다음 기간 초과수익, t값, 적중률, 등급\n", g.pivot(index="순위기준", columns="다음", values="v").reindex(o + ["지속점수"])[o].to_string())
    print("\n", D.round(4).to_string(index=False))
