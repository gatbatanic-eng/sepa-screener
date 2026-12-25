"""전략 탐색 4라운드: 신흥국 (PREREG.md).  python round4.py 캐시폴더 [seal E4,E5]"""
from lab import *
F6 = {"BM": ("BE-ME", 1.0), "OP": ("OP", 1.0), "MOM": ("Prior_12_2", 3.0)}
def build(end=END, mult=1):
    m = table("Emerging_5_Factors", None, end); mk, rf = m["Mkt-RF"] + m["RF"], m["RF"]; L = {}
    for x, (f, c) in F6.items():
        t = table(f"Emerging_Markets_6_Portfolios_ME_{f}", None, end); assert t.shape[1] == 6 and "SMALL Hi" in t.columns[2] and "BIG Hi" in t.columns[5], list(t)
        L[x, "소"] = t.iloc[:, 2] - mult * (c + 1.5) / 1200; L[x, "대"] = t.iloc[:, 5] - mult * c / 1200
    mix = lambda s: pd.concat([L[x, s] for x in F6], axis=1).mean(axis=1, skipna=False).dropna()
    E = {"E1 대형 가치": L["BM", "대"], "E2 대형 수익성": L["OP", "대"], "E3 대형 모멘텀": L["MOM", "대"], "E4 대형 세 가지": mix("대"), "E5 소형 세 가지": mix("소")}
    E["E6 대형+소형"] = ((E["E4 대형 세 가지"] + E["E5 소형 세 가지"]) / 2).dropna(); return E, mk, rf
if __name__ == "__main__":
    pd.set_option("display.width", 220, "display.max_columns", 30)
    if "seal" in sys.argv:
        E, mk, rf = build(pd.Timestamp("2099-01-01")); r = pd.concat([v for k, v in E.items() if k[:2] in sys.argv[3].split(",")], axis=1).mean(axis=1)["2023-01":]; print("봉인", r.index[0].date(), r.index[-1].date(), stats(r, mk, rf)); sys.exit()
    E, mk, rf = build(); V = pd.DataFrame({k: dict(start=str(r.dropna().index[0].date()), **stats(r, mk, rf)) for k, r in E.items()}).T; V["p"] = V.t.map(p1); V = V.sort_values("p"); n = len(V)
    V["holm"] = np.maximum.accumulate([min(1, p * (n - i)) for i, p in enumerate(V.p)]); V["ok"] = (V.holm < .003125) & (V.h1 > 0) & (V.h2 > 0) & (V.sh > V.msh)
    E2 = build(mult=2)[0]; V["비용2배 초과"] = [stats(E2[k], mk, rf)["ex"] for k in V.index]
    V.to_csv(Path(__file__).parent / "r4.csv", float_format="%.5f"); print(V.map(lambda v: round(v, 4) if isinstance(v, float) else v).T.to_string())
