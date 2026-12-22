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

x, y = a["ExitState"].fillna("-"), b["ExitState"].reindex(a.index).fillna("-")
g = collections.defaultdict(list)
for i in a.index:
    if x[i] != y[i]: g[f"{x[i]} -> {y[i]}"].append((a.at[i, "종목명"], a.at[i, "종가"], b.at[i, "종가"]))
for k, v in g.items(): print("@ EXIT", k, v)
print("@ 미확정", [(a.at[c, "종목명"], a.at[c, "상태"], a.at[c, "제외사유"], b.at[c, "상태"]) for c in bad if c in a.index])
z = (a["종가"].astype(float) / b["종가"].astype(float) - 1).abs().dropna(); print("@ 21일 종가 차이", len(z), "같음", int((z < 1e-6).sum()), "1% 이상", int((z >= .01).sum()), "3% 이상", int((z >= .03).sum()))
