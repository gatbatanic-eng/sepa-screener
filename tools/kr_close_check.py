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
for c in ("005380", "007570", "005930"):
    for k in out:
        if c in out[k]: print(names.get(c, c), k, out[k][c].tail(4)[[x for x in ("Open", "High", "Low", "Close", "Volume") if x in out[k][c]]].to_dict("index"))
