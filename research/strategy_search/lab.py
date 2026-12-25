"""전략 탐색 1라운드 (PREREG.md).  python lab.py"""
import io, re, sys, zipfile
from pathlib import Path
import numpy as np, pandas as pd, requests
from math import erfc, sqrt

END = pd.Timestamp("2022-12-31"); CACHE = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/ff"); CACHE.mkdir(exist_ok=True)

def raw(name):
    f = CACHE / f"{name}.csv"
    if not f.exists():
        r = requests.get(f"https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/{name}_CSV.zip", headers={"User-Agent": "Mozilla/5.0"}, timeout=90); r.raise_for_status()
        z = zipfile.ZipFile(io.BytesIO(r.content)); f.write_bytes(z.read(z.namelist()[0]))
    return f.read_bytes().decode("latin1").splitlines()

def table(name, start=None, end=END):
    """첫 표(시가총액 가중 월간). end 이후 값은 읽지 않는다."""
    L = raw(name); i = next(k for k, x in enumerate(L) if re.match(r"\s*\d{6}\s*,", x))
    if "Factors" not in name and "Factor" not in name:
        assert any("alue Weight" in x for x in L[max(0, i - 6):i]), name
    head = [c.strip() for c in L[i - 1].split(",")][1:]; rows = []
    for x in L[i:]:
        if not re.match(r"\s*\d{6}\s*,", x): break
        rows.append([c.strip() for c in x.split(",")])
    d = pd.DataFrame(rows).set_index(0).astype(float); d.columns = head[:d.shape[1]]
    d.index = pd.to_datetime(d.index, format="%Y%m") + pd.offsets.MonthEnd(0)
    d = d.where(d > -99) / 100
    return d[(d.index <= end) & (d.index >= (start or "1900"))]

def nw(x, L=6):
    x = np.asarray(x, float); n = len(x); e = x - x.mean(); v = e @ e / n
    for k in range(1, L + 1): v += 2 * (1 - k / (L + 1)) * (e[k:] @ e[:-k]) / n
    return x.mean() / sqrt(v / n)
p1 = lambda t: .5 * erfc(t / sqrt(2))

UNI = {"BE-ME": "BM", "CF-P": "CFP", "E-P": "EP", "D-P": "DP", "OP": "OP", "INV": "INV", "AC": "AC", "BETA": "BETA", "NI": "NI", "VAR": "VAR", "RESVAR": "RESVAR"}
PRI = {"12_2": "MOM", "1_0": "REV", "60_13": "LTR"}
SZ = {"BM": "25_Portfolios_5x5", "OP": "25_Portfolios_ME_OP_5x5", "INV": "25_Portfolios_ME_INV_5x5", "AC": "25_Portfolios_ME_AC_5x5", "BETA": "25_Portfolios_ME_BETA_5x5", "NI": "25_Portfolios_ME_NI_5x5",
      "VAR": "25_Portfolios_ME_VAR_5x5", "RESVAR": "25_Portfolios_ME_RESVAR_5x5", "MOM": "25_Portfolios_ME_Prior_12_2", "REV": "25_Portfolios_ME_Prior_1_0", "LTR": "25_Portfolios_ME_Prior_60_13"}
TWO = {("BM", "OP"): "25_Portfolios_BEME_OP_5x5", ("BM", "INV"): "25_Portfolios_BEME_INV_5x5", ("OP", "INV"): "25_Portfolios_OP_INV_5x5"}
THREE = {("BM", "OP"): "32_Portfolios_ME_BEME_OP_2x4x4", ("BM", "INV"): "32_Portfolios_ME_BEME_INV_2x4x4", ("OP", "INV"): "32_Portfolios_ME_OP_INV_2x4x4"}
REG = ["Europe", "Japan", "Asia_Pacific_ex_Japan"]; RS = {"BM": "BE-ME", "OP": "OP", "INV": "INV", "MOM": "Prior_12_2"}
def cost(x, small): 
    c = {"MOM": 1.5, "LTR": 1.0, "VAR": 2.5, "RESVAR": 2.5, "REV": 4.0}.get(x)
    return ((c + .5 * small) if c else (1.0 if small else .5)) / 1200

def candidates(end=END):
    """이름 -> (비용 차감 수익, 비용, 해외 대응 정보)"""
    C = {}
    for f, x in UNI.items():
        t = table(f"Portfolios_Formed_on_{f}", "1963-07", end); q = [c for c in t if c in ("Lo 20", "Hi 20")]; assert len(q) == 2, (f, list(t))
        for c, e in zip(("Lo 20", "Hi 20"), (0, 4)): C[f"{x}{'하위' if e == 0 else '상위'}20%"] = (t[c], cost(x, 0), ("uni", x, e))
    for f, x in PRI.items():
        t = table(f"10_Portfolios_Prior_{f}", "1963-07", end)
        for j, e in ((0, 0), (9, 4)): C[f"{x}{'하위' if e == 0 else '상위'}10%"] = (t.iloc[:, j], cost(x, 0), ("uni", x, e))
    for x, f in SZ.items():
        t = table(f, "1963-07", end)
        if x == "NI" and t.shape[1] == 35: t = t.iloc[:, [7 * a + b for a in range(5) for b in (0, 3, 4, 5, 6)]]      # 크기마다 순매입(<0)·0·발행 5분위. 하위 끝은 순매입
        assert t.shape[1] == 25, f
        for s in (1, 2, 3, 4):
            for e in (0, 4): C[f"크기{s+1}/5 x {x}{'하위' if e == 0 else '상위'}"] = (t.iloc[:, 5 * s + e], cost(x, s < 3), ("size", x, s, e))
    for (a, b), f in TWO.items():
        t = table(f, "1963-07", end); assert t.shape[1] == 25, f
        for i in range(25): C[f"{a}{i//5+1}/5 x {b}{i%5+1}/5"] = (t.iloc[:, i], cost(a, 0), None)
    for (a, b), f in THREE.items():
        t = table(f, "1963-07", end); assert t.shape[1] == 32, f
        for i in range(32): C[f"{'소형' if i < 16 else '대형'} x {a}{i%16//4+1}/4 x {b}{i%4+1}/4"] = (t.iloc[:, i], cost(a, i < 16), ("three", i) if (a, b) == ("BM", "OP") else None)
    return C

def region(key, end=END, start="1990-07"):
    """지역별 비용 차감 초과수익"""
    out = {}
    for r in REG:
        m = table(f"{r}_5_Factors", start, end); mk = m["Mkt-RF"] + m["RF"]
        if key[0] == "three": s = table(f"{r}_32_Portfolios_ME_BE-ME_OP_2x4x4", start, end).iloc[:, key[1]]; c = cost("BM", key[1] < 16)
        else:
            t = table(f"{r}_25_Portfolios_ME_{RS[key[1]]}", start, end)
            if key[0] == "uni": s = t.iloc[:, [5 * k + key[2] for k in (2, 3, 4)]].mean(axis=1); c = cost(key[1], 0)
            else: s = t.iloc[:, 5 * key[2] + key[3]]; c = cost(key[1], key[2] < 3)
        out[r] = (s - c - mk).dropna()
    return pd.DataFrame(out)

def stats(r, mk, rf):
    x = (r - mk).dropna(); r = r[x.index]; m = mk[x.index]; f = rf[x.index]; sh = lambda y: (y - f).mean() / (y - f).std() * sqrt(12)
    yr = (1 + r).groupby(r.index.year).prod() - (1 + m).groupby(m.index.year).prod(); w = ((1 + r).rolling(12).apply(np.prod, raw=True) > (1 + m).rolling(12).apply(np.prod, raw=True))[11:]
    dd = lambda y: ((1 + y).cumprod() / (1 + y).cumprod().cummax() - 1).min()
    return dict(n=len(x), ex=x.mean() * 1200, t=nw(x), h1=x[:len(x)//2].mean() * 1200, h2=x[len(x)//2:].mean() * 1200, sh=sh(r), msh=sh(m), yr=(yr > 0).mean(), w12=w.mean(), dd=dd(r), mdd=dd(m))

if __name__ == "__main__":
    ALPHA = .025
    F = table("F-F_Research_Data_5_Factors_2x3", "1963-07"); mk, rf = F["Mkt-RF"] + F["RF"], F["RF"]
    C = candidates(); print("후보", len(C))
    rows = []
    for k, (r, c, reg) in C.items():
        r = r - c; a = stats(r[:"1999-12"], mk, rf); rows.append(dict(k=k, reg=reg, **a))
    T = pd.DataFrame(rows).set_index("k"); T["ok"] = (T.t >= 3) & (T.h1 > 0) & (T.h2 > 0) & (T.sh > T.msh) & (T.n > 400)
    T.drop(columns="reg").to_csv(Path(__file__).parent / "r1_find.csv", float_format="%.4f"); P = T[T.ok]
    print("찾기 통과", len(P)); V = []
    for k in P.index:
        r, c, reg = C[k]; r = (r - c)["2000-01":]; b = stats(r, mk, rf); x = (r - mk).dropna(); b.update(k=k, a1=x[:"2010-12"].mean() * 1200, a2=x["2011-01":].mean() * 1200, p=p1(b["t"]))
        if reg and (reg[0] == "three" or reg[1] in RS): g = region(reg); b.update(반=int((g.mean() > 0).sum()), rt=nw(g.mean(axis=1).dropna()), rex=g.mean().mean() * 1200)
        V.append(b)
    V = pd.DataFrame(V).set_index("k").sort_values("p"); n = len(V); V["holm"] = np.maximum.accumulate([min(1, p * (n - i)) for i, p in enumerate(V.p)])
    V["us_ok"] = (V.holm < ALPHA) & (V.a1 > 0) & (V.a2 > 0) & (V.sh > V.msh); V["int_ok"] = (V.반 >= 2) & (V.rt >= 2); V["final"] = V.us_ok & V.int_ok
    V.to_csv(Path(__file__).parent / "r1_confirm.csv", float_format="%.4f"); pd.set_option("display.width", 250, "display.max_columns", 30, "display.max_rows", 200)
    print(V[["ex", "t", "holm", "a1", "a2", "sh", "msh", "yr", "w12", "반", "rex", "rt", "us_ok", "int_ok", "final"]].round(3).head(45).to_string()); print("미국 확인", V.us_ok.sum(), "해외 확인", V.int_ok.sum(), "최종", V.final.sum())
