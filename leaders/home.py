"""홈(docs/index.html)이 읽는 요약. 최근 10거래일의 섹터 등락과 날짜별로 많이 오른 종목을 담는다.
섹터 등락은 주도주 지도와 같은 동일가중 지수로 계산한다. 순위를 보여줄 뿐 매수 신호가 아니며, 실전 기록(history)과는 무관하다."""
from __future__ import annotations

import pandas as pd

from .names import ko

DAYS = 10
MIN_DAY_VAL = {"kr": 5e9, "us": 5e7}                                 # 그날 거래대금 하한(원·달러). 화면에도 적혀 있다
UNIT = {"kr": 1e8, "us": 1e6}                                        # 억원·백만 달러


def _p(x, n=1):
    return None if pd.isna(x) else round(float(x) * 100, n)


def market(m, A, g, ok, V, u):
    """A 가격, g 섹터 지수, ok 편입 여부, V 거래대금, u 종목 정보(symbol 색인)."""
    ds = A.index[-DAYS:]; last = ds[-1]
    R = {n: A / A.shift(n) - 1 for n in (1, 5, 21)}; Gd, Gw, Gm = (g / g.shift(n) - 1 for n in (1, 5, 21))
    size = u["sector"].value_counts()
    text = lambda x: x if isinstance(x, str) else "미분류"

    def row(c, d):
        """[코드, 이름, 섹터, 산업, 하루, 1주, 1개월, 거래대금]"""
        ind = u["industry"][c]
        return [c.split(".")[0] if m == "kr" else c, u["name"][c], text(u["sector"][c]), ko(ind) if isinstance(ind, str) else "미분류",
                *[_p(R[n].at[d, c]) for n in (1, 5, 21)], round(float(V.at[d, c]) / UNIT[m])]

    def ranked(d):
        return R[1].loc[d][ok.loc[d] & (V.loc[d] >= MIN_DAY_VAL[m])].dropna().sort_values(ascending=False, kind="stable").index

    days = {}
    for d in ds[:-1]:                                                # 지난 날짜는 전체 상위 10개와 섹터별 상위 5개만
        top = ranked(d); keep, seen = [], {}
        for i, c in enumerate(top):
            s = text(u["sector"][c]); seen[s] = seen.get(s, 0) + 1
            if i < 10 or seen[s] <= 5:
                keep.append(row(c, d))
        days[str(d.date())] = keep
    sectors = {k: {"d": [_p(x, 2) for x in Gd[k].loc[ds]], "w": _p(Gw[k].loc[last], 2), "m": _p(Gm[k].loc[last], 2), "n": int(size[k])} for k in g}
    return {"date": str(last.date()), "dates": [str(d.date()) for d in ds], "sectors": sectors, "now": [row(c, last) for c in ranked(last)], "days": days}
