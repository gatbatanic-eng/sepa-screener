"""전략 탐색 2라운드 (PREREG.md).  python round2.py 캐시폴더"""
from lab import *
ALPHA = .0125; OUT = Path(__file__).parent
MIX = {"B1 가치+수익성+모멘텀": [("BM", 4), ("OP", 4), ("MOM", 4)], "B2 여섯 가지": [("BM", 4), ("OP", 4), ("INV", 0), ("MOM", 4), ("NI", 0), ("VAR", 0)],
       "B3 방어형": [("OP", 4), ("INV", 0), ("NI", 0), ("VAR", 0)], "B4 가치+모멘텀": [("BM", 4), ("MOM", 4)]}

def mixes(C, end=END):
    leg = lambda x, e: sum(C[f"크기{s}/5 x {x}{'하위' if e == 0 else '상위'}"][0] - C[f"크기{s}/5 x {x}{'하위' if e == 0 else '상위'}"][1] for s in (3, 4, 5)) / 3
    M = {k: pd.concat([leg(*c) for c in v], axis=1).mean(axis=1, skipna=False) for k, v in MIX.items()}
    I = table("49_Industry_Portfolios", "1926-07", end); past = (1 + I).rolling(12).apply(np.prod, raw=True); rk = past.shift(1).rank(axis=1, ascending=False)
    M["B5 산업 모멘텀"] = I.where(rk <= 5).mean(axis=1)["1963-07":] - .02 / 12; M["B6 여섯 가지+산업"] = (M["B2 여섯 가지"] + M["B5 산업 모멘텀"]) / 2
    return M

def gross_region(reg):
    g = region(reg); c = cost("BM", reg[1] < 16) if reg[0] == "three" else cost(reg[1], reg[0] == "size" and reg[2] < 3)
    return g + c

if __name__ == "__main__":
    F = table("F-F_Research_Data_5_Factors_2x3", "1963-07"); mk, rf = F["Mkt-RF"] + F["RF"], F["RF"]; C = candidates(); R = []
    def add(k, fam, r, reg, sg):
        a = stats(r[:"1999-12"], mk, rf); ok = sg * a["t"] >= (3 if fam == "A" else 2) and sg * a["h1"] > 0 and sg * a["h2"] > 0 and (fam == "B" or a["sh"] < a["msh"]) and a["n"] > 400
        row = dict(k=k, fam=fam, find_ex=a["ex"], find_t=a["t"], ok=ok)
        if ok:
            r = r["2000-01":]; b = stats(r, mk, rf); x = (r - mk).dropna(); row.update(b, a1=x[:"2010-12"].mean() * 1200, a2=x["2011-01":].mean() * 1200, p=p1(sg * b["t"]))
            g = None
            if fam == "A" and reg and (reg[0] == "three" or reg[1] in RS): g = gross_region(reg)
            if fam == "B" and k in MIX:
                g = sum(sum(region(("size", x, s, e)) for s in (2, 3, 4)) / 3 for x, e in [c for c in MIX[k] if c[0] in RS]) / len([c for c in MIX[k] if c[0] in RS])
            if g is not None: row.update(반=int((sg * g.mean() > 0).sum()), rex=g.mean().mean() * 1200, rt=nw(g.mean(axis=1).dropna()))
        R.append(row)
    for k, (r, c, reg) in C.items(): add(k, "A", r, reg, -1)
    for k, r in mixes(C).items(): add(k, "B", r, None, 1)
    T = pd.DataFrame(R).set_index("k"); T.to_csv(OUT / "r2_all.csv", float_format="%.4f"); V = T[T.ok].sort_values("p").copy(); n = len(V)
    V["holm"] = np.maximum.accumulate([min(1, p * (n - i)) for i, p in enumerate(V.p)]); sg = np.where(V.fam == "A", -1, 1)
    V["us_ok"] = (V.holm < ALPHA) & (sg * V.a1 > 0) & (sg * V.a2 > 0) & (sg * (V.sh - V.msh) > 0); has = V.반.notna(); V["int_ok"] = has & (V.반 >= 2) & (sg * V.rt >= 2)
    V["grade"] = np.where(V.us_ok & V.int_ok, "A", np.where(V.us_ok & ~has, "B", "")); V.to_csv(OUT / "r2_confirm.csv", float_format="%.4f")
    pd.set_option("display.width", 260, "display.max_columns", 40, "display.max_rows", 200)
    print("후보", len(T), "찾기 통과 A", (V.fam == "A").sum(), "B", (V.fam == "B").sum()); print(T[T.fam == "B"][["find_ex", "find_t", "ok"]].round(2))
    print(V[["fam", "find_t", "ex", "t", "holm", "a1", "a2", "sh", "msh", "yr", "w12", "반", "rex", "rt", "grade"]].round(3).head(60).to_string()); print(V.grade.value_counts().to_dict())
