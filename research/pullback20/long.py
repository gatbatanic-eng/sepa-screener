"""코스피 60일선 조건 장기 시험. 규칙은 LONG_PREREG.md. 사용: python long.py <prices.pkl 폴더> [결과 폴더]"""
import sys
from pathlib import Path
import numpy as np
import pandas as pd
from backtest import COST, signals, thin

H = 20
COLS = ["r5", "r10", "r20", "stop"]
SPLIT, SEEN = pd.Timestamp("2018-01-01"), pd.Timestamp("2025-09-25")
S0, END = pd.Timestamp("2010-01-04"), pd.Timestamp("2026-12-24")


def outcomes(d, m20):
    """backtest.outcomes와 같은 정의를 벡터로 계산. path[t, k-1] = 진입가 대비 t+k 종가."""
    o, c, l, h, v = (d[k].to_numpy(float) for k in ("open", "close", "low", "high", "volume"))
    n, idx = len(c), np.arange(len(c))
    e = np.r_[o[1:], np.nan]
    e[np.r_[(v[1:] <= 0) | ((h[1:] == l[1:]) & (o[1:] >= c[:-1] * np.where(d.index[1:] < "2015-06-15", 1.145, 1.29))), True]] = np.nan
    cp = np.r_[c, np.full(H, np.nan)]
    path = np.lib.stride_tricks.sliding_window_view(cp, H + 1)[:n, 1:] / e[:, None]
    nxt = lambda m: np.minimum.accumulate(np.where(m, idx, n)[::-1])[::-1]       # i 이후(포함) 첫 True 위치
    brk, trd = np.r_[nxt(c < m20.to_numpy(float) * 0.97), n, n], np.r_[nxt(v > 0), n, n]
    j = brk[idx + 1]
    q = trd[np.minimum(j + 1, n)]
    x = np.where(j < idx + H, np.r_[o, np.nan][q] / e, path[:, H - 1])
    x[idx + H >= n] = np.nan
    return {"r5": path[:, 4] - 1 - COST, "r10": path[:, 9] - 1 - COST, "r20": path[:, 19] - 1 - COST, "stop": x - 1 - COST}, path


def ci(t, col, n=2000):
    """신호일(달력) 기준 60거래일 블록 부트스트랩 95% 구간."""
    g = t.groupby("i")[col].agg(["sum", "count"])
    g = g.reindex(range(g.index.min(), g.index.max() + 1), fill_value=0).to_numpy(float)
    b = 60
    if len(g) < b * 4: return np.nan, np.nan
    rng = np.random.default_rng(0)
    cs = np.vstack([np.zeros(2), np.cumsum(np.vstack([g, g[:b]]), 0)])
    s = cs[b:b + len(g)] - cs[:len(g)]
    k = s[rng.integers(0, len(g), (n, -(-len(g) // b)))].sum(1)
    return tuple(np.percentile(k[:, 0] / k[:, 1], [2.5, 97.5]) * 100)


def row(name, t, col="r20"):
    q = t[t[col].notna()]
    if len(q) == 0: return {"구분": name, "건수": 0}
    x = q[col]; e = q["x_" + col]; lo, hi = ci(q, "x_" + col); alo, ahi = ci(q, col)
    return {"구분": name, "건수": len(q), "신호일": q.i.nunique(), "승률%": (x > 0).mean() * 100, "평균%": x.mean() * 100, "평균95%": f"{alo:+.1f}~{ahi:+.1f}", "중앙값%": x.median() * 100,
            "익/손": x[x > 0].mean() / -x[x <= 0].mean(), "전종목%": q["b_" + col].mean() * 100, "초과%p": e.mean() * 100, "초과95%": f"{lo:+.2f}~{hi:+.2f}", "시장이긴%": (e > 0).mean() * 100}


def account(day_path, on, start, stop):
    """day_path[i] = i일 신호 묶음의 평균 경로(20열, 신호 없으면 NaN). 20등분 계좌의 일별 평가액."""
    cash = np.ones(H); eq = []; cur = [None] * H
    for i in range(start, stop + 1):
        for s in range(H):
            if cur[s] is not None and i - cur[s] == H: cash[s] *= day_path[cur[s], H - 1] - COST; cur[s] = None
        eq.append(np.mean([cash[s] * (day_path[cur[s], i - cur[s] - 1] if cur[s] is not None and i > cur[s] else 1) for s in range(H)]))
        s = i % H
        if on[i] and i + H <= stop and np.isfinite(day_path[i, H - 1]): cur[s] = i
    return np.array(eq)


def perf(e):
    e = np.asarray(e, float); r = e[1:] / e[:-1] - 1; y = len(r) / 246
    return {"연복리%": ((e[-1] / e[0]) ** (1 / y) - 1) * 100, "변동성%": r.std() * 246 ** .5 * 100, "최대낙폭%": (e / np.maximum.accumulate(e) - 1).min() * 100, "최종배수": e[-1] / e[0]}


def main():
    x = pd.read_pickle(Path(sys.argv[1]) / "prices.pkl")
    P = x["prices"]; ks, kq = P["^KS11"].close, P["^KQ11"].close
    cal = P["005930.KS"].index; N = len(cal)
    up = lambda s, n: (s > s.rolling(n).mean()).reindex(cal).ffill().fillna(False).to_numpy(bool)
    F = {n: up(ks, n) for n in (20, 60, 120, 200)}; Fq = up(kq, 60)
    base = {(m, c): np.zeros((2, N)) for m in ("KOSPI", "KOSDAQ") for c in COLS}
    apath, acnt = np.zeros((N, H)), np.zeros(N)
    out, nbad, univ = [], 0, np.zeros(N)
    for r in x["universe"].itertuples():
        d = P.get(r.Code + (".KS" if r.mkt == "KOSPI" else ".KQ"))
        if d is None or len(d) < 90: continue
        d = d[(d[["open", "high", "low", "close"]] > 0).all(axis=1) & d.index.isin(cal)]
        if len(d) < 90: continue
        i = cal.get_indexer(d.index)
        s = signals(d); res, path = outcomes(d, s.m20)
        w = pd.Series(d.close.pct_change().abs().to_numpy() > np.where(d.index < "2015-06-15", 0.155, 0.305))
        near = (w.rolling(60, min_periods=1).max().astype(bool) | w[::-1].rolling(21, min_periods=1).max()[::-1].astype(bool)).to_numpy()
        ok = (s.m20.notna() & (d.volume > 0)).to_numpy() & ~near & (d.index >= S0)
        univ[i[ok]] += 1
        for c in COLS:
            g = ok & np.isfinite(res[c]); np.add.at(base[r.mkt, c], (slice(None), i[g]), np.vstack([res[c][g], np.ones(g.sum())]))
        g = ok & np.isfinite(path[:, -1]); apath[i[g]] += path[g]; acnt[i[g]] += 1
        sig = s.sig.to_numpy(bool)
        pick = {"all": thin(s.sig), "on": thin(pd.Series(sig & F[60][i])), "off": thin(pd.Series(sig & ~F[60][i]))}
        for n in (20, 120, 200): pick[f"on{n}"] = thin(pd.Series(sig & F[n][i]))
        pick["onown"] = thin(pd.Series(sig & (F[60] if r.mkt == "KOSPI" else Fq)[i]))
        anyp = np.logical_or.reduce(list(pick.values()))
        nbad += int((pick["on"] & near & (d.index >= S0)).sum())
        k = np.flatnonzero(anyp & ok)
        if len(k) == 0: continue
        t = pd.DataFrame({"i": i[k], "date": d.index[k], "code": r.Code, "name": r.Name, "mkt": r.mkt, "close": d.close.to_numpy()[k], "entry": np.r_[d.open.to_numpy()[1:], np.nan][k], "amt20": s.amt20.to_numpy()[k]})
        for c in COLS: t[c] = res[c][k]
        for a, b in pick.items(): t[a] = b[k]
        for q in range(H): t[f"p{q}"] = path[k, q]
        out.append(t)
    t = pd.concat(out, ignore_index=True)
    for c in COLS:
        b = {m: base[m, c][0] / np.where(base[m, c][1] > 0, base[m, c][1], np.nan) for m in ("KOSPI", "KOSDAQ")}
        t["b_" + c] = np.where(t.mkt == "KOSPI", b["KOSPI"][t.i], b["KOSDAQ"][t.i]); t["x_" + c] = t[c] - t["b_" + c]
    t.to_pickle(Path(sys.argv[1]) / "tl.pkl")
    pd.set_option("display.width", 250); pd.set_option("display.max_columns", 40); pd.set_option("display.unicode.east_asian_width", True)
    show = lambda title, rows: print(f"\n## {title}\n" + pd.DataFrame(rows).round(2).to_string(index=False))
    T, on, off = t[t.date < SEEN], t[t.on & (t.date < SEEN)], t[t.off & (t.date < SEEN)]
    a0, a1 = cal.searchsorted(S0), cal.searchsorted(SEEN)
    print("종목", x["universe"].shape[0], "비교군 종목수 2010/2015/2020/2025", [int(univ[cal.searchsorted(pd.Timestamp(z))]) for z in ("2010-03-02", "2015-03-02", "2020-03-02", "2025-03-04")], "ON 날 비율", F[60][a0:a1].mean().round(3), "단절 제외 ON 신호", nbad)
    show("판단 구간 20일 보유", [row("조건 없음", T[T["all"]]), row("ON 코스피>60일선", on), row("OFF", off), row("ON 2010~2017", on[on.date < SPLIT]), row("ON 2018~2025-09", on[on.date >= SPLIT]), row("ON 코스피", on[on.mkt == "KOSPI"]), row("ON 코스닥", on[on.mkt == "KOSDAQ"]), row("ON 10억+", on[on.amt20 >= 1e9]), row("ON 100억+", on[on.amt20 >= 1e10])])
    show("ON, 보유 방식", [row(c, on, c) for c in COLS])
    show("민감도 20일 보유", [row(f"코스피>{n}일선", T[T[f'on{n}']]) for n in (20, 120, 200)] + [row("각 시장 지수>60일선", T[T.onown])])
    show("ON 연도별", [row(str(y), q) for y, q in t[t.on].groupby(t.date.dt.year)])
    s = t[t.date >= SEEN]; show("참고: 이미 본 구간", [row("조건 없음", s[s["all"]]), row("ON", s[s.on]), row("OFF", s[s.off])])
    pc = [f"p{q}" for q in range(H)]
    def dp(q): z = np.full((N, H), np.nan); g = q[q.p19.notna()].groupby("i")[pc].mean(); z[g.index] = g.to_numpy(); return z
    al = np.where(acnt[:, None] > 0, apath / np.maximum(acnt, 1)[:, None], np.nan)
    A, k = np.ones(N, bool), ks.reindex(cal).ffill().to_numpy()
    for nm, z in (("판단 구간 2010-01~2025-09-24", a1 - 1), ("전체 ~2026-12-24", N - 1)):
        show("계좌 " + nm, [{"계좌": a} | perf(e) for a, e in (("눌림목 ON", account(dp(t[t.on]), A, a0, z)), ("눌림목 조건없음", account(dp(t[t["all"]]), A, a0, z)), ("전 종목, ON인 날만", account(al, F[60], a0, z)), ("전 종목 항상", account(al, A, a0, z)), ("코스피 보유", k[a0:z + 1]))])
    if len(sys.argv) > 2:
        q = t[t.on].sort_values(["date", "code"]); o = q[["date", "code", "name", "mkt", "close", "entry"]].copy(); o.columns = ["신호일", "종목코드", "종목명", "시장", "신호일종가", "진입가_다음날시가"]
        for c, n in zip(COLS, ("5일%", "10일%", "20일%", "손절형%")): o[n] = (q[c] * 100).round(2)
        o["20일초과%p"] = (q.x_r20 * 100).round(2); o["신호일"] = o["신호일"].dt.date
        o.to_csv(Path(sys.argv[2]) / "trades_long_on.csv", index=False, encoding="utf-8-sig")


if __name__ == "__main__": main()
