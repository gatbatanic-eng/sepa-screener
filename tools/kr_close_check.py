"""한국 일봉 출처별 종가 비교(읽기 전용 점검). 기준은 저장소의 증권사 마감 리포트(docs/market/kr_close)의 정규장 종가."""
import glob, json, os, time, traceback
import numpy as np, pandas as pd, requests

ref, names = {}, {}
for p in sorted(glob.glob("docs/market/kr_close/2026-1*.json")):
    j = json.load(open(p, encoding="utf-8")); d = os.path.basename(p)[:10]
    for w in j.get("watch", []):
        if w.get("close"): ref[(w["code"], d)] = float(w["close"]); names[w["code"]] = w["name"]
codes = pd.Series([c for c, _ in ref]).value_counts().index[:40].tolist()
for c in ("005930", "000660", "005380", "007570"):
    if c not in codes: codes.append(c)
print("종목", len(codes), "기준값", sum(c in codes for c, _ in ref))
START = "2025-01-02"

def fdr_(prefix):
    import FinanceDataReader as fdr
    print("fdr", fdr.__version__) if prefix == "" else None
    return lambda c: fdr.DataReader(prefix + c, START)
def yahoo(c):
    import yfinance as yf
    for s in (".KS", ".KQ"):
        f = yf.download(c + s, start=START, auto_adjust=False, progress=False, threads=False)
        if f is not None and len(f):
            if isinstance(f.columns, pd.MultiIndex): f.columns = f.columns.get_level_values(0)
            return f
    raise ValueError("empty")
def ext(c):
    import screening
    return screening._download_naver_history(c, START, pd.Timestamp.today().normalize())
def krx(c):
    from pykrx import stock
    f = stock.get_market_ohlcv_by_date("20261001", "20261221", c, adjusted=False)
    return f.rename(columns={"종가": "Close", "고가": "High", "저가": "Low", "시가": "Open", "거래량": "Volume"})
def mobile(c):
    r = requests.get(f"https://m.stock.naver.com/api/stock/{c}/price", params={"pageSize": 60, "page": 1}, headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
    r.raise_for_status(); j = r.json()
    if c == "005380": print("mobile 행 예시", j[1])
    n = lambda v: float(str(v).replace(",", ""))
    return pd.DataFrame({"Close": [n(x["closePrice"]) for x in j], "High": [n(x["highPrice"]) for x in j], "Low": [n(x["lowPrice"]) for x in j], "Volume": [n(x["accumulatedTradingVolume"]) for x in j]}, index=pd.to_datetime([x["localTradedAt"][:10] for x in j]))

out = {}
for k, fn in {"FDR기본": fdr_(""), "FDR-KRX": fdr_("KRX:"), "Yahoo": yahoo, "Naver외부차트": ext, "Naver모바일": mobile, "pykrx": krx}.items():
    got, bad = {}, 0
    for c in codes:
        try:
            f = fn(c); f.index = pd.to_datetime(f.index).tz_localize(None).normalize(); got[c] = f.sort_index()
        except Exception as e:
            bad += 1
            if bad == 1: print(k, "첫 실패", repr(e)[:160])
            if bad >= 4 and not got: break
        time.sleep(.1)
    out[k] = got
    v = [(got[c].at[pd.Timestamp(d), "Close"], r) for (c, d), r in ref.items() if c in got and pd.Timestamp(d) in got[c].index]
    v = [(a, b) for a, b in v if np.isfinite(a)]
    e = np.array([abs(a / b - 1) for a, b in v])
    print(f"[{k}] 종목 {len(got)} 실패 {bad} 비교 {len(e)} 일치 {(e < 1e-6).mean() if len(e) else float('nan'):.1%} 평균오차 {e.mean() * 100 if len(e) else float('nan'):.2f}% 최대 {e.max() * 100 if len(e) else float('nan'):.1f}%")
a, b = out["FDR기본"], out["Yahoo"]
R = {}
for c in set(a) & set(b):
    j = a[c][["Open", "High", "Low", "Close", "Volume"]].join(b[c][["Open", "High", "Low", "Close", "Volume"]], rsuffix="_y", how="inner").dropna()
    for col in ("Open", "High", "Low", "Close", "Volume"):
        R.setdefault(col, []).append((j[col] / j[col + "_y"] - 1).abs())
for col, v in R.items():
    s = pd.concat(v); g = s.groupby(s.index.to_period("M")); print(col, "월별 불일치 비율", {str(k): round(float((x > 1e-3).mean()), 2) for k, x in g}, "중앙 차이%", round(float(s.median() * 100), 3))

print("== 야후 불일치를 날짜별로")
for k in ("Yahoo", "FDR기본"):
    z = {}
    for (c, d), r in ref.items():
        if c in out[k] and pd.Timestamp(d) in out[k][c].index: z.setdefault(d, []).append(abs(out[k][c].at[pd.Timestamp(d), "Close"] / r - 1) > 1e-6)
    print(k, {d[5:]: f"{sum(v)}/{len(v)}" for d, v in sorted(z.items())})
print("== 네이버-야후 종가가 다른 비율, 9월")
D = pd.concat([((a[c].Close / b[c].Close.reindex(a[c].index) - 1).abs() > 1e-3).where(b[c].Close.reindex(a[c].index).notna()) for c in set(a) & set(b)])
g = D.loc[(D.index >= "2026-08-24") & (D.index <= "2026-10-02")].dropna().astype(float); print({str(k.date())[5:]: round(v, 2) for k, v in g.groupby(g.index).mean().items()})
import csv
import yfinance as yf
rows = [r for r in csv.DictReader(open("tools/theme_map.csv", encoding="utf-8")) if r["market"] == "kr"]
sym = {r["code"] + (".KQ" if r["exchange"] == "KOSDAQ" else ".KS"): r["code"] for r in rows}
f = pd.concat([yf.download(list(sym)[i:i + 100], start="2025-06-01", auto_adjust=False, progress=False, group_by="column") for i in range(0, len(sym), 100)], axis=1)
C = f["Close"].rename(columns=sym); print("야후 최근 거래일 종가가 있는 비율", {str(k.date())[5:]: round(float(v), 3) for k, v in C.notna().mean(axis=1).tail(8).items()}, "종목", C.shape[1])
import FinanceDataReader as fdr
from concurrent.futures import ThreadPoolExecutor
def one(c):
    try: return c, fdr.DataReader(c, "2025-06-01")
    except Exception: return c, None
nv = {c: x for c, x in ThreadPoolExecutor(6).map(one, list(sym.values())) if x is not None and len(x) > 260}
N = pd.DataFrame({c: x.Close for c, x in nv.items()}); NH = pd.DataFrame({c: x.High for c, x in nv.items()}); H = f["High"].rename(columns=sym)
ix = N.index.intersection(C.index); ix = ix[ix < pd.Timestamp.today().normalize()]; co = [c for c in N if c in C]
N, NH, C, H = N.loc[ix, co].astype(float), NH.loc[ix, co].astype(float), C.loc[ix, co].astype(float), H.loc[ix, co].astype(float)
base = (N / C - 1).abs(); keep = [c for c in co if base[c].loc[:"2026-08-31"].median() < 1e-3]; N, NH, C, H = N[keep], NH[keep], C[keep], H[keep]
ok = N.notna() & C.notna() & (ix >= "2026-10-01")[:, None]
print("비교 종목", len(keep), "10월 이후 종목·일", int(ok.values.sum()), "종가 차이 평균%", round(float((N / C - 1).abs().where(ok).stack().mean() * 100), 3), "1% 넘게 다른 비율", round(float(((N / C - 1).abs() > .01).where(ok).stack().mean()), 3))
def cmp(name, x, y):
    x, y = x & ok, y & ok; print(name, "네이버", int(x.values.sum()), "정규장", int(y.values.sum()), "네이버에만", int((x & ~y).values.sum()), "정규장에만", int((y & ~x).values.sum()))
for n in (20, 50): cmp(f"{n}일 고가 돌파", (N > NH.shift(1).rolling(n).max()) & (N.shift(1) <= NH.shift(2).rolling(n).max()), (C > H.shift(1).rolling(n).max()) & (C.shift(1) <= H.shift(2).rolling(n).max()))
cmp("50일선 이탈(새로)", (N < N.rolling(50).mean()) & (N.shift(1) >= N.shift(1).rolling(50).mean()), (C < C.rolling(50).mean()) & (C.shift(1) >= C.shift(1).rolling(50).mean()))
r3 = lambda P: (P / P.shift(63) - 1).rank(axis=1, pct=True) * 100
q = (r3(N) - r3(C)).abs().where(ok).stack(); print("3개월 상대강도 백분위 차이 평균", round(float(q.mean()), 2), "5점 넘게", round(float((q > 5).mean()), 3))
