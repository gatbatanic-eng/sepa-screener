"""고치기 전/후 세파 한국 스크리닝을 같은 목록으로 돌려 비교(읽기 전용)."""
import collections, glob, json, os, sys, time
import pandas as pd
import screening, kr_regular_close as rc
fixed = screening.regular_close
listing = screening.fetch_stock_listing("KRX"); listing = screening.enrich_kr_listing_market_data(listing)
screening.fetch_stock_listing = lambda m: listing.copy(); screening.enrich_kr_listing_market_data = lambda l: l
basis = collections.Counter(); kept = collections.Counter(); bad = []
def spy(frame, code, market=None):
    out = fixed(frame, code, market)
    if rc.is_kr_stock(code):
        basis[out.attrs.get("krCloseBasis")] += 1; kept[out.attrs.get("krAfterMarketBars", 0) > 0] += 1
        if out.attrs.get("krCloseBasis") != "regular": bad.append(code)
    return out
R = {}
for k, fn in (("전", lambda f, c, m=None: f), ("후", spy)):
    screening.regular_close = fn; t = time.time()
    R[k] = screening.run_screening("KR", screening.TOP_N_DEFAULT, screening.MAX_WORKERS_DEFAULT).set_index("종목코드"); print("@", k, "초", round(time.time() - t), "상태", R[k]["상태"].value_counts().to_dict())
print("@ 보정 근거", dict(basis), "중간 날 미보정", dict(kept), bad[:20])
a, b = R["전"], R["후"]; print("@ 열", list(a.columns))
ref = json.load(open("docs/market/kr_close/2026-12-21.json", encoding="utf-8")); W = {w["code"]: w["close"] for w in ref["watch"] if w.get("close")}
col = "현재가" if "현재가" in a else [c for c in a if "종가" in c or c == "Close"][0]
for k in R: m = [c for c in W if c in R[k].index and pd.notna(R[k].at[c, col])]; print("@ 21일 증권사 종가와 일치", k, sum(float(R[k].at[c, col]) == W[c] for c in m), "/", len(m))
for c in ("전체통과(8개AND)", "EntryState", "ExitState", "BreakoutSignal", "돌파신호", "유니버스포함"):
    if c not in a: continue
    x, y = a[c].fillna("-").astype(str), b[c].reindex(a.index).fillna("-").astype(str)
    print("@", c, "전", x.value_counts().to_dict(), "후", y.value_counts().to_dict(), "바뀐 종목", int((x != y).sum()))
    if c != "ExitState" and c != "유니버스포함":
        d = [(a.at[i, "종목명"], x[i], y[i]) for i in a.index if x[i] != y[i]]; print("@   ", d[:60])
print("@ 레거시·야후 최신일", screening._latest_closed_kr_session())
codes = [c for c in listing["Code"].astype(str) if rc.is_kr_stock(c)][:1500]; t = time.time()
from concurrent.futures import ThreadPoolExecutor
got = dict(zip(codes, ThreadPoolExecutor(8).map(rc.fetch_yahoo, codes))); last = pd.Timestamp("2026-12-21")
print("@ 대량 1500종목 초", round(time.time() - t), "빈 응답", sum(len(v) == 0 for v in got.values()), "21일 있음", sum(last in v.index for v in got.values()))
for p in sorted(glob.glob("docs/market/money_flow/2026*.json")):
    d = os.path.basename(p)[:8]; day = f"{d[:4]}-{d[4:6]}-{d[6:]}"; n = rc.broker_closes(day)
    m = [(n[c], got[c].at[pd.Timestamp(day), "Close"]) for c in n if c in got and pd.Timestamp(day) in got[c].index]
    print("@ 증권사 파일", day, "신뢰" if n else "사용 안 함", len(m), "야후와 일치", round(sum(abs(x / y - 1) < 1e-4 for x, y in m) / max(len(m), 1), 3))
