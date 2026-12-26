"""상장 목록 + 야후 일봉(2년)을 받아 prices.pkl로 저장. 사용: python fetch.py <fdr_krx_data_cache 경로> <출력 폴더> [시작일 YYYY-MM-DD]"""
import sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pandas as pd, requests

src, out = Path(sys.argv[1]) / "data/listing/krx", Path(sys.argv[2])
lists = [pd.read_csv(src / f"{d}.csv", dtype={"Code": str}, encoding="utf-8-sig") for d in ("2026-12-24", "2026-09-23")]
u = pd.concat(lists).drop_duplicates("Code")[["Code", "Name", "Market", "Marcap"]]
u = u[u.Market.str.startswith(("KOSPI", "KOSDAQ")) & u.Code.str.endswith("0") & ~u.Name.str.contains("스팩")]
u["mkt"] = u.Market.str[:6].str.strip()
u["now"] = u.Code.isin(lists[0].Code)
SPAN = {"interval": "1d"} | ({"period1": int(pd.Timestamp(sys.argv[3]).timestamp()), "period2": int(time.time())} if len(sys.argv) > 3 else {"range": "2y"})
s = requests.Session(); s.headers["User-Agent"] = "Mozilla/5.0"
s.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=12))

def get(sym):
    err = None
    for k in range(4):
        try:
            r = s.get(f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}", params=SPAN, timeout=15)
            if r.status_code == 404: return sym, None, "404"
            r.raise_for_status()
            j = r.json()["chart"]["result"][0]; m = j["meta"]
            q = j["indicators"]["quote"][0]
            if not q or not j.get("timestamp"): return sym, None, "empty"
            d = pd.DataFrame({c: q[c] for c in ("open", "high", "low", "close", "volume")},
                             index=pd.to_datetime(j["timestamp"], unit="s", utc=True).tz_convert("Asia/Seoul").tz_localize(None).normalize())
            d = d[~d.index.duplicated(keep="last")]
            t = pd.Timestamp(m["regularMarketTime"], unit="s", tz="UTC").tz_convert("Asia/Seoul")
            return sym, d.dropna(), (str(t), m["regularMarketPrice"], m.get("regularMarketDayHigh"), m.get("regularMarketDayLow"), m.get("regularMarketVolume"))
        except Exception as e:
            err = repr(e)[:120]; time.sleep(2 * (k + 1))
    return sym, None, err

syms = [c + (".KS" if m == "KOSPI" else ".KQ") for c, m in zip(u.Code, u.mkt)] + ["^KS11", "^KQ11"]
t0 = time.time()
with ThreadPoolExecutor(10) as ex: res = list(ex.map(get, syms))
pd.to_pickle({"universe": u, "prices": {a: b for a, b, _ in res if b is not None}, "meta": {a: c for a, _, c in res}}, out / "prices.pkl")
bad = [(a, c) for a, b, c in res if b is None]
print(len(syms), "ok", len(syms) - len(bad), "bad", len(bad), bad[:25], round(time.time() - t0), "s")
