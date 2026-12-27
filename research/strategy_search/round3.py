"""전략 탐색 3라운드 (PREREG.md).  python round3.py 캐시폴더 [seal]"""
from lab import *
def indmom(I, top=5, look=12, skip=0, cost_y=.02):
    past = (1 + I).rolling(look).apply(np.prod, raw=True).shift(1 + skip); W = (past.rank(axis=1, ascending=False) <= top) & I.notna(); W = W.div(W.sum(axis=1), axis=0)
    r = (W * I.fillna(0)).sum(axis=1).where(W.sum(axis=1) > .99); g = W.shift(1) * (1 + I.shift(1).fillna(0)); g = g.div(g.sum(axis=1), axis=0)
    return r - cost_y / 12, (W - g).abs().sum(axis=1) / 2 * 12              # 수익, 연 편도 교체율
if __name__ == "__main__":
    seal = "seal" in sys.argv; end = pd.Timestamp("2099-01-01") if seal else END
    F = table("F-F_Research_Data_Factors", "1926-07", end); mk, rf = F["Mkt-RF"] + F["RF"], F["RF"]; I = {n: table(f"{n}_Industry_Portfolios", "1926-07", end) for n in ((49,) if seal else (17, 30, 49))}
    r, to = indmom(I[49]); show = lambda k, a: print(k, {i: round(float(v), 3) for i, v in a.items()})
    if seal:
        show("봉인 " + str(I[49].index[-1].date()), stats(r["2023-01":], mk, rf)); print((((1 + r["2023-01":]).groupby(r["2023-01":].index.year).prod() - 1) * 100).round(1).to_dict(), (((1 + mk["2023-01":]).groupby(mk["2023-01":].index.year).prod() - 1) * 100).round(1).to_dict()); sys.exit()
    a = stats(r["1927-07":"1963-06"], mk, rf); show("판정 1927-07~1963-06", a); print("통과" if a["t"] >= 2.5 and a["h1"] > 0 and a["h2"] > 0 and a["sh"] > a["msh"] else "탈락", "연 편도 교체율", round(to["1963-07":].mean(), 2))
    print("참고(비용 2% 뺀 초과 연%p / t): 1927~63 | 1963~99 | 2000~22")
    for n in I:
        for top in (3, 5, 10):
            for look, sk in ((12, 0), (12, 1), (6, 0)):
                q = indmom(I[n], top, look, sk)[0]; z = [stats(q[a:b], mk, rf) for a, b in (("1927-07", "1963-06"), ("1963-07", "1999-12"), ("2000-01", "2022-12"))]
                print(n, "산업 상위", top, look, "개월", "1개월 제외" if sk else "", " | ".join(f"{x['ex']:+.1f} / {x['t']:.1f}" for x in z))
