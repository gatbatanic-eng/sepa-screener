"""실전 기록: 그날의 순위를 한 번만 저장하고, 시간이 지난 뒤 실제 수익률로 채점한다."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .engine import LB

from pathlib import Path

DIR = Path(__file__).resolve().parent / "history"
START = {"kr": "2026-12-28", "us": "2026-12-24"}      # 종목 목록을 넓힌 뒤 첫 기록부터 채점(이전 기록은 보관만 한다)


def files(m):
    return sorted((DIR / m).glob("*.csv.gz"))


def read(f):
    return pd.read_csv(f, dtype={"코드": str})


def known(m):
    """지금까지 기록에 나온 종목 코드."""
    return set().union(*(set(d.loc[d["단위"] == "종목", "코드"]) for d in map(read, files(m)))) if files(m) else set()


def save(m, d, G, S):
    """이미 있는 날짜는 다시 쓰지 않는다."""
    f = DIR / m / f"{d.date()}.csv.gz"
    if f.exists():
        return False
    c = [*LB, "지속"]; f.parent.mkdir(parents=True, exist_ok=True)
    x = pd.concat([t[c].assign(단위=k, 코드=t.index) for k, t in G.items()] + [S[[*c, "섹터", "산업"]].assign(단위="종목", 코드=S.index)])
    x[["단위", "코드", "섹터", "산업", *c]].to_csv(f, index=False, float_format="%.4g", compression={"method": "gzip", "mtime": 0})
    return True


def score(m, adj):
    """기간 p 순위 상위의 다음 같은 길이 기간(t+1 종가 -> t+1+h 종가) 초과수익과 적중률 평균."""
    fs = [f for f in files(m) if f.name[:10] >= START.get(m, "")]; P = adj[adj.notna().sum(axis=1) >= .5 * adj.ffill(limit=5).notna().sum(axis=1)].ffill()   # 거래가 멈춘 종목은 마지막 가격 유지
    acc = {l: {p: [] for p in LB} for l in ("섹터", "산업", "종목")}; lost = 0
    for f in fs:
        t = pd.Timestamp(f.name[:10])
        if t not in P.index:
            continue
        i = P.index.get_loc(t); D = None
        for p, h in LB.items():
            if i + 1 + h >= len(P):
                continue
            D = read(f) if D is None else D
            s = D[D["단위"] == "종목"].set_index("코드"); fw = (P.iloc[i + 1 + h] / P.iloc[i + 1] - 1).reindex(s.index)
            lost += int(fw.isna().sum())
            for l in acc:
                sig = D[D["단위"] == l].set_index("코드")[p]
                x = pd.DataFrame({"s": sig, "f": fw if l == "종목" else fw.groupby(s[l]).mean()}).dropna()
                if len(x) < 5:
                    continue
                n = 3 if l == "섹터" else max(1, round(.2 * len(x))); top = x.nlargest(n, "s")["f"]
                acc[l][p].append((top.mean() - x["f"].mean(), (top > x["f"].median()).mean()))
    tab = {l: {p: [len(v), *[round(float(z), 5) for z in np.mean(v, axis=0)]] if v else None for p, v in q.items()} for l, q in acc.items()}
    return {"일수": len(fs), "시작": fs[0].name[:10] if fs else START.get(m), "누락": lost, "표": tab}
