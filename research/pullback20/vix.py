"""VIX·공포탐욕지수 조건 시험. 규칙은 VIX_PREREG.md. 사용: python vix.py <2000년부터의 prices.pkl 폴더> <vixcls.csv> <fear-greed.csv>"""
import sys
from pathlib import Path
import numpy as np
import pandas as pd
from backtest import COST, signals, thin
from long import H, account, outcomes, perf

S0, NEW_END, SEEN = pd.Timestamp("2001-01-02"), pd.Timestamp("2010-01-01"), pd.Timestamp("2025-09-25")
VB = [("<15", 0, 15), ("15~20", 15, 20), ("20~25", 20, 25), ("25~30", 25, 30), ("30~40", 30, 40), ("40+", 40, 999)]
GB = [("<25", -1, 25), ("25~45", 25, 45), ("45~55", 45, 55), ("55~75", 55, 75), ("75+", 75, 101)]


def ci(q, col, lv, n=3000, b=60):
    g = q.groupby("i")[col].agg(["sum", "count"])
    g = g.reindex(range(g.index.min(), g.index.max() + 1), fill_value=0).to_numpy(float)
    if len(g) < b * 4: return np.nan, np.nan
    cs = np.vstack([np.zeros(2), np.cumsum(np.vstack([g, g[:b]]), 0)]); s = cs[b:b + len(g)] - cs[:len(g)]
    k = s[np.random.default_rng(0).integers(0, len(g), (n, -(-len(g) // b)))].sum(1); k = k[k[:, 1] > 0]
    return tuple(np.percentile(k[:, 0] / k[:, 1], [(100 - lv) / 2, (100 + lv) / 2]) * 100)


def row(name, q, lv=98.3):
    q = q[q.r20.notna()]
    if len(q) == 0: return {"구분": name, "건수": 0}
    lo, hi = ci(q, "x", lv); a, z = ci(q, "r20", lv)
    return {"구분": name, "건수": len(q), "신호일": q.i.nunique(), "승률%": (q.r20 > 0).mean() * 100, "평균%": q.r20.mean() * 100, "평균구간": f"{a:+.1f}~{z:+.1f}", "중앙값%": q.r20.median() * 100,
            "전종목%": q.b.mean() * 100, "초과%p": q.x.mean() * 100, "초과구간": f"{lo:+.2f}~{hi:+.2f}"}


def episodes(on, gap=20):
    k = np.flatnonzero(on); return 0 if len(k) == 0 else 1 + int((np.diff(k) > gap).sum())


def main():
    x = pd.read_pickle(Path(sys.argv[1]) / "prices.pkl"); P = x["prices"]
    cal = P["005930.KS"].index; N = len(cal)
    asof = lambda s: s.dropna().sort_index().reindex(cal, method="ffill").to_numpy(float)
    fred = pd.read_csv(sys.argv[2], index_col=0, parse_dates=True).iloc[:, 0]
    fg0 = pd.read_csv(sys.argv[3], index_col=0, parse_dates=True)["Fear Greed"]
    v = asof(fred[fred.index >= "1999"]); g = asof(fg0[~fg0.index.duplicated(keep="last")])
    ks = P["^KS11"].close.reindex(cal).ffill().to_numpy()
    conds = {"A": v < 20, "B": v >= 30, "C": g < 25, "all": np.ones(N, bool)}
    conds |= {f"v{i}": (v >= a) & (v < b) for i, (_, a, b) in enumerate(VB)} | {f"g{i}": (g >= a) & (g < b) for i, (_, a, b) in enumerate(GB)}
    base = {m: np.zeros((2, N)) for m in ("KOSPI", "KOSDAQ")}; ap, ac = np.zeros((N, H)), np.zeros(N); out = []; univ = np.zeros(N)
    for r in x["universe"].itertuples():
        d = P.get(r.Code + (".KS" if r.mkt == "KOSPI" else ".KQ"))
        if d is None: continue
        d = d[(d[["open", "high", "low", "close"]] > 0).all(axis=1) & d.index.isin(cal)]
        if len(d) < 90: continue
        i = cal.get_indexer(d.index); s = signals(d); res, path = outcomes(d, s.m20)
        w = pd.Series(d.close.pct_change().abs().to_numpy() > np.where(d.index < "2015-06-15", 0.155, 0.305))
        near = (w.rolling(60, min_periods=1).max().astype(bool) | w[::-1].rolling(21, min_periods=1).max()[::-1].astype(bool)).to_numpy()
        ok = (s.m20.notna() & (d.volume > 0)).to_numpy() & ~near & (d.index >= S0); univ[i[ok]] += 1
        q = ok & np.isfinite(res["r20"]); base[r.mkt][0, i[q]] += res["r20"][q]; base[r.mkt][1, i[q]] += 1
        ap[i[q]] += path[q]; ac[i[q]] += 1
        sig = s.sig.to_numpy(bool); pick = {c: thin(pd.Series(sig & m[i])) for c, m in conds.items()}
        k = np.flatnonzero(np.logical_or.reduce(list(pick.values())) & ok)
        if len(k) == 0: continue
        t = pd.DataFrame({"i": i[k], "date": d.index[k], "mkt": r.mkt, "amt20": s.amt20.to_numpy()[k], "r20": res["r20"][k]} | {c: m[k] for c, m in pick.items()} | {f"p{j}": path[k, j] for j in range(H)})
        out.append(t)
    t = pd.concat(out, ignore_index=True)
    b = {m: base[m][0] / np.where(base[m][1] > 0, base[m][1], np.nan) for m in base}
    t["b"] = np.where(t.mkt == "KOSPI", b["KOSPI"][t.i], b["KOSDAQ"][t.i]); t["x"] = t.r20 - t.b
    t.to_pickle(Path(sys.argv[1]) / "tv.pkl")
    pd.set_option("display.width", 250); pd.set_option("display.max_columns", 40); pd.set_option("display.unicode.east_asian_width", True)
    show = lambda a, rows: print(f"\n## {a}\n" + pd.DataFrame(rows).round(2).to_string(index=False))
    a0, m0, a1 = (cal.searchsorted(z) for z in (S0, NEW_END, SEEN))
    print("비교군 종목수 2001/2005/2010/2025", [int(univ[cal.searchsorted(pd.Timestamp(z))]) for z in ("2001-06-01", "2005-06-01", "2010-06-01", "2025-06-02")])
    J = t[t.date < SEEN]
    show("주 가설, 판단 구간 2001~2025-09", [row(n, J[J[c]]) for n, c in (("조건 없음", "all"), ("A VIX<20", "A"), ("B VIX>=30", "B"), ("C 공포탐욕<25", "C"))])
    parts = [("새 구간 2001~2009", J.date < NEW_END), ("2010~2025-09", J.date >= NEW_END)]
    show("구간별", [row(f"{c} {n}", J[J[c] & m]) for c in ("all", "A", "B") for n, m in parts] + [row("C 2011~2017", J[J.C & (J.date < "2018-01-01")]), row("C 2018~2025-09", J[J.C & (J.date >= "2018-01-01")])])
    show("거래대금 100억 이상", [row(c, J[J[c] & (J.amt20 >= 1e10)]) for c in "ABC"])
    fk = np.full(N, np.nan); fk[:N - H - 1] = ks[H + 1:] / ks[1:-H] - 1      # t일 밤 VIX를 본 뒤 t+1 종가에 사서 20거래일
    al = np.where(ac > 0, ap[:, -1] / np.maximum(ac, 1) - 1, np.nan)
    jd = (np.arange(N) >= a0) & (np.arange(N) < a1)
    def bucket(names, pre):
        rows = []
        for i, (n, *_) in enumerate(names):
            m = conds[f"{pre}{i}"] & jd; q = J[J[f"{pre}{i}"] & J.r20.notna()]
            rows.append({"구간": n, "날수": int(m.sum()), "국면수": episodes(m), "눌림목건수": len(q), "눌림목평균%": q.r20.mean() * 100, "눌림목승률%": (q.r20 > 0).mean() * 100, "초과%p": q.x.mean() * 100,
                         "전종목(일평균,비용전)%": np.nanmean(al[m]) * 100, "코스피20일%": np.nanmean(fk[m]) * 100, "코스피승률%": (fk[m] > 0).mean() * 100,
                         "코스피 2001~09%": np.nanmean(fk[m & (np.arange(N) < m0)]) * 100 if (m & (np.arange(N) < m0)).any() else np.nan, "코스피 2010~%": np.nanmean(fk[m & (np.arange(N) >= m0)]) * 100})
        return rows
    show("VIX 구간별", bucket(VB, "v")); show("공포탐욕 구간별(2011~)", bucket(GB, "g"))
    rows = []
    for lv in (25, 30, 35, 40):                                                   # 보조(탐색): 60거래일 이상 만에 처음 lv를 넘은 날의 다음 날 종가에 코스피 매수
        k = np.flatnonzero((v >= lv) & jd); f = [j for n, j in enumerate(k) if n == 0 or j - k[n - 1] > 60]
        z = {h: np.array([ks[j + 1 + h] / ks[j + 1] - 1 for j in f if j + 1 + h < N]) * 100 for h in (20, 60, 120, 250)}
        dd = [(ks[j + 1:j + 252].min() / ks[j + 1] - 1) * 100 for j in f]
        rows.append({"VIX": lv, "횟수": len(f)} | {f"{h}일 평균%": a.mean() for h, a in z.items()} | {f"{h}일 플러스": f"{(a > 0).sum()}/{len(a)}" for h, a in z.items()} | {"1년내 추가하락 중앙%": np.median(dd), "최악%": min(dd)})
        if lv == 30: print("\nVIX 30 첫 돌파일", [(str(cal[j].date()), round(a, 1), round(c, 1)) for j, a, c in zip(f, z[20], z[120])])
    show("보조: 공포 국면 첫 돌파에 코스피 매수", rows)
    al20 = {h: np.array([ks[j + 1 + h] / ks[j + 1] - 1 for j in range(a0, a1) if j + 1 + h < N]) * 100 for h in (20, 60, 120, 250)}
    print("아무 날이나 코스피 평균%", {h: round(a.mean(), 2) for h, a in al20.items()}, "플러스%", {h: round((a > 0).mean() * 100) for h, a in al20.items()})
    q = pd.DataFrame({"i": np.arange(N), "f": fk, "on": v >= 30})[jd]; q = q[q.f.notna()]
    G = lambda m: pd.DataFrame({"s": q.f.where(m, 0), "n": m.astype(float)}).to_numpy(); X, Y = G(q.on), G(~q.on); L = len(q); rng = np.random.default_rng(0); D = []
    for _ in range(3000):
        w = (rng.integers(0, L, L // 60 + 1)[:, None] + np.arange(60)).ravel() % L; a, c = X[w].sum(0), Y[w].sum(0)
        if a[1] > 0: D.append(a[0] / a[1] - c[0] / c[1])
    print("코스피 20일: VIX>=30 날", round(q.f[q.on].mean() * 100, 2), "그 외", round(q.f[~q.on].mean() * 100, 2), "차이 95%", np.percentile(D, [2.5, 97.5]).round(4) * 100)
    m = jd; print("코스피 전체 20일 평균%", round(np.nanmean(fk[m]) * 100, 2), "전 종목", round(np.nanmean(al[m]) * 100, 2))
    s = t[t.date >= SEEN]; show("참고 2025-09-25 이후", [row(c, s[s[c]]) for c in ("all", "A", "B", "C")])
    yb = t[t.B & t.r20.notna()].groupby(t.date.dt.year).agg(건수=("r20", "size"), 신호일=("i", "nunique"), 평균=("r20", "mean"), 초과=("x", "mean")); print("\n## B 연도별\n", yb.round(4))
    pc = [f"p{j}" for j in range(H)]
    def dp(q): z = np.full((N, H), np.nan); e = q[q.p19.notna()].groupby("i")[pc].mean(); z[e.index] = e.to_numpy(); return z
    A = np.ones(N, bool); alp = np.where(ac[:, None] > 0, ap / np.maximum(ac, 1)[:, None], np.nan)
    c0 = cal.searchsorted(pd.Timestamp("2011-01-03"))
    show("계좌 2001~2025-09-24", [{"계좌": n} | perf(e) for n, e in [(f"눌림목 {c}", account(dp(t[t[c]]), A, a0, a1 - 1)) for c in ("all", "A", "B")] + [("코스피 보유", ks[a0:a1])]])
    show("계좌 2011~2025-09-24", [{"계좌": "눌림목 C"} | perf(account(dp(t[t.C]), A, c0, a1 - 1)), {"계좌": "코스피 보유"} | perf(ks[c0:a1])])


if __name__ == "__main__": main()
