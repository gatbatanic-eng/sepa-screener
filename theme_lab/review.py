"""테마 분류 점검(python -m theme_lab.review). 같은 테마 종목이 실제로 함께 움직이는지 본다. 신호 성과(오르고 내린 결과)는 계산하지 않는다.
수익률은 시장(동일가중) 대비 초과분, 5거래일 합. 최근 2년(RECENT)과 전체 기간을 따로 낸다."""
from __future__ import annotations

import json
import logging

import numpy as np
import pandas as pd

from .data import OUT, daily_returns, load_map, load_map_all, load_prices

RECENT, MIN_OBS = 500, 60
log = logging.getLogger("theme_lab.review")


def weekly_excess(ret: pd.DataFrame) -> pd.DataFrame:
    x = ret.sub(ret.mean(axis=1), axis=0)
    g = np.arange(len(x))[::-1] // 5
    w = x.groupby(g).sum(min_count=4)
    return w.loc[sorted(w.index, reverse=True)]


def theme_corr(w: pd.DataFrame, theme: pd.Series) -> tuple[pd.DataFrame, pd.DataFrame]:
    """종목×테마 상관. 자기 테마는 자신을 뺀 평균과 비교한다."""
    w = w[[c for c in w if w[c].notna().sum() >= MIN_OBS]]
    th = theme.reindex(w.columns)
    names = sorted(th.unique())
    s = pd.DataFrame({n: w.loc[:, th == n].sum(axis=1) for n in names})
    k = pd.DataFrame({n: w.loc[:, th == n].notna().sum(axis=1) for n in names})
    out = {}
    for c in w:
        row = {}
        for n in names:
            own = th[c] == n
            cnt = k[n] - (w[c].notna() if own else 0)
            if (th == n).sum() - own < 2:
                continue
            row[n] = w[c].corr((s[n] - (w[c].fillna(0) if own else 0)) / cnt.where(cnt >= 2))
        out[c] = row
    return pd.DataFrame(out).T.reindex(columns=names), (s / k.where(k >= 2))


def run(market: str, tm: pd.DataFrame, group_col: str = "theme") -> dict:
    close, _, _ = load_prices(market, tm)
    ret = daily_returns(close, market)
    sub = tm[tm["market"] == market].set_index("code")
    res = {"stocks": int(close.shape[1]), "requested": len(sub), "from": str(close.index[0].date()), "to": str(close.index[-1].date())}
    for key, r in (("recent", ret.iloc[-RECENT:]), ("full", ret)):
        w = weekly_excess(r)
        c, tr = theme_corr(w, sub[group_col])
        base, _ = theme_corr(w, sub["sector"]) if "sector" in sub else (None, None)
        cc = w[c.index].corr(min_periods=MIN_OBS)
        np.fill_diagonal(cc.values, np.nan)
        st = []
        for code in c.index:
            row = c.loc[code].dropna()
            own = row.get(sub.at[code, group_col], np.nan)
            near = cc[code].dropna().nlargest(6)
            st.append({"code": code, "own": None if own != own else round(float(own), 2), "rank": None if own != own else int((row > own).sum() + 1),
                       "top": [[t, round(float(v), 2)] for t, v in row.nlargest(3).items()],
                       "near": [[sub.at[n, "name"], sub.at[n, group_col], round(float(v), 2)] for n, v in near.items()]})
        pair = tr.corr(min_periods=MIN_OBS)
        ps = [[a, b, round(float(pair.at[a, b]), 2)] for i, a in enumerate(pair) for b in pair.columns[i + 1:] if pair.at[a, b] >= 0.55]
        th = {}
        for n in sorted(sub[group_col].unique()):
            m = [x for x in c.index if sub.at[x, group_col] == n]
            iu = cc.loc[m, m].values[np.triu_indices(len(m), 1)] if len(m) > 1 else np.array([])
            th[n] = {"n": len(m), "pair": round(float(np.nanmean(iu)), 2) if len(iu) and np.isfinite(iu).any() else None}
        o = [s["own"] for s in st if s["own"] is not None]
        res[key] = {"measured": len(st), "ownMean": round(float(np.mean(o)), 3), "rank1": round(float(np.mean([s["rank"] == 1 for s in st if s["rank"]])), 3),
                    "sectorOwnMean": round(float(np.nanmean([base.at[x, sub.at[x, "sector"]] for x in base.index])), 3) if base is not None else None,
                    "themes": th, "themePairs": sorted(ps, key=lambda x: -x[2]), "stocksDetail": st}
    return res


def sectors(tm: pd.DataFrame) -> pd.DataFrame:
    import sector_strength as ss
    codes = {m: set(tm.loc[tm["market"] == m, "code"]) for m in ("kr", "us")}
    s = {**{("kr", c): v["sector"] for c, v in ss.kr_sector_map(codes["kr"], False).items()}, **{("us", c): v["sector"] for c, v in ss.us_sector_map(codes["us"], False).items()}}
    return tm.assign(sector=[s.get((m, c), "미분류") for m, c in zip(tm["market"], tm["code"])])


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    tm = sectors(load_map())
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "review.json").write_text(json.dumps({m: run(m, tm) for m in ("kr", "us")}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    ex = load_map_all()                                    # 한국 추가 종목까지 넣은 점검
    (OUT / "review_extra.json").write_text(json.dumps({"kr": run("kr", ex[ex["market"] == "kr"])}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    from .expect import main as expect_main
    expect_main(load_map())                                # 기대값 표


if __name__ == "__main__":
    main()
