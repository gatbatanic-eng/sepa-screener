"""산업 모멘텀 검산과 사후 진단(판정에 쓰지 않음).  python diag.py 캐시폴더"""
from round3 import *
F = table("F-F_Research_Data_Factors", "1926-07"); mk, rf = F["Mkt-RF"] + F["RF"], F["RF"]; I = table("49_Industry_Portfolios", "1926-07"); r, to = indmom(I)
q = {}                                                    # 검산: 달마다 반복문으로 다시 계산
for i in range(12, len(I)):
    h = I.iloc[i - 12:i]; h = h.loc[:, h.notna().all()]; s = {c: np.prod([1 + v for v in h[c]]) for c in h}; q[I.index[i]] = np.mean([I.iloc[i][c] for c in sorted(s, key=s.get)[-5:]]) - .02 / 12
q = pd.Series(q); print("검산 최대 차이", (q - r).abs().max(), "달 수", len(q))
def alpha(x):
    d = pd.DataFrame({"y": x - rf, "m": mk - rf}).dropna(); X = np.c_[np.ones(len(d)), d.m]; b = np.linalg.lstsq(X, d.y, rcond=None)[0]; e = d.y - X @ b; return b[0] * 1200, nw(e + b[0]), b[1]
for a, b in (("1927-07", "1963-06"), ("1963-07", "1999-12"), ("2000-01", "2022-12"), ("1927-07", "2022-12")):
    z = stats(r[a:b], mk, rf); al = alpha(r[a:b]); g = lambda y: ((1 + y).prod() ** (12 / len(y)) - 1) * 100
    print(a, b, f"연복리 {g(r[a:b]):.1f} 시장 {g(mk[a:b]):.1f} | 초과 t {z['t']:.2f} | 베타 {al[2]:.2f} 알파 {al[0]:.1f}(t {al[1]:.2f}) | 이긴 해 {z['yr']:.0%} | 낙폭 {z['dd']:.0%} 시장 {z['mdd']:.0%} | 변동성 {r[a:b].std()*1200/12**.5:.0f}% 시장 {mk[a:b].std()*1200/12**.5:.0f}%")
x = (r - mk).dropna()["1927-07":]; print("10년 묶음 초과 연%p", {f"{y}": round(x[str(y):str(y + 9)].mean() * 1200, 1) for y in range(1930, 2021, 10)}); w = x.rolling(120).mean().dropna(); print("10년 보유 시 시장을 이긴 비율(겹침)", round((w > 0).mean(), 2), "5년", round((x.rolling(60).mean().dropna() > 0).mean(), 2))
for c in (.01, .02, .04): print("연 비용", c, {f"{a}~": round(stats(indmom(I, cost_y=c)[0][a:b], mk, rf)["ex"], 1) for a, b in (("1927-07", "1963-06"), ("1963-07", "1999-12"), ("2000-01", "2022-12"))})
y = x["2000":]; print("2000~22 최고 12개월 빼면 초과", round(y.sort_values()[:-12].mean() * 1200, 1), "연도별", (y.groupby(y.index.year).sum() * 100).round(0).astype(int).to_dict())
