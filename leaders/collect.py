"""주도주 스크리너 자료 수집.  python -m leaders.collect [dev|now|all]

dev: 검증용(2022-12-31까지만 저장).  now: 현재 순위용(최근 약 16개월). 두 자료는 섞지 않는다.
"""
from __future__ import annotations

import io
import json
import re
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = HERE / "data"
DEV_END = pd.Timestamp("2022-12-31")
UA = {"User-Agent": "Mozilla/5.0 AppleWebKit/537.36"}
FRENCH = {"us_ind49": "49_Industry_Portfolios_daily", "us_ind12": "12_Industry_Portfolios_daily",
          "us_mom": "10_Portfolios_Prior_12_2", "us_rev": "10_Portfolios_Prior_1_0", "us_long": "10_Portfolios_Prior_60_13"}
GICS_KO = {"Information Technology": "정보기술", "Health Care": "헬스케어", "Financials": "금융", "Consumer Discretionary": "경기소비재",
           "Communication Services": "커뮤니케이션", "Industrials": "산업재", "Consumer Staples": "필수소비재", "Energy": "에너지",
           "Utilities": "유틸리티", "Real Estate": "부동산", "Materials": "소재"}


SP = {500: ("대형", 480, 520), 400: ("중형", 380, 420), 600: ("소형", 570, 630)}


def sp_table(n):
    r = requests.get(f"https://en.wikipedia.org/wiki/List_of_S%26P_{n}_companies", headers=UA, timeout=60)
    r.raise_for_status()
    return pd.read_html(io.StringIO(r.text), attrs={"id": "constituents"})[0]


def sp1500(get=sp_table):
    """S&P 500(대형)·400(중형)·600(소형). 지수를 옮기는 중이라 두 곳에 나오면 큰 쪽으로 센다."""
    out = []
    for n, (size, lo, hi) in SP.items():
        t = get(n).copy()
        for c in ("Symbol", "Security", "GICS Sector", "GICS Sub-Industry"):
            t[c] = t[c].astype("str").str.replace(r"\[\d+\]", "", regex=True).str.strip()      # 위키백과 각주 번호
        u = pd.DataFrame({"symbol": t["Symbol"].astype(str).str.strip().str.replace(".", "-", regex=False), "name": t["Security"],
                          "sector": t["GICS Sector"].map(GICS_KO), "industry": t["GICS Sub-Industry"], "added": pd.NaT, "size": size})
        if not lo <= len(u) <= hi or u[["symbol", "sector", "industry"]].isna().any().any():
            raise ValueError(f"S&P {n} 목록이 이상함: {len(u)}종목")
        out.append(u)
    return pd.concat(out).drop_duplicates("symbol").reset_index(drop=True)


def fill_sector(sec, industry):
    """섹터가 빈 종목은 같은 산업 종목들의 거래소 공식 섹터(source=krx) 중 가장 많은 것을 따른다. 근거가 없으면 비워 둔다."""
    t = pd.DataFrame({"s": [x.get("sector") for x in sec], "src": [x.get("source") for x in sec], "i": list(industry)})
    k = t[(t["src"] == "krx") & t["i"].notna()].groupby(["i", "s"]).size().reset_index(name="n").sort_values(["n", "s"], ascending=[False, True])
    return t["s"].fillna(t["i"].map(k.drop_duplicates("i").set_index("i")["s"])).tolist()


def common_stocks(t):
    """상장 목록(Code·Name·Market) -> 코스피·코스닥 보통주. 우선주(코드 끝이 0이 아님)·스팩·코넥스를 뺀다."""
    t = pd.DataFrame({"code": t["Code"].astype(str).str.zfill(6), "name": t["Name"].astype(str).str.strip(),
                      "market": t["Market"].astype(str).str.upper().str.extract(r"(KOSPI|KOSDAQ)")[0]})
    t = t[t["market"].notna() & t["code"].str.fullmatch(r"[0-9A-Z]{5}0") & ~t["name"].str.contains("스팩")]
    t = t.drop_duplicates("code").sort_values("code").reset_index(drop=True)
    if not 1800 <= len(t) <= 3000:
        raise ValueError(f"한국 목록이 이상함: {len(t)}종목")
    return t


def korea():
    """한국 목록. 한국 시각으로 달이 바뀐 뒤 첫 실행 때만 새로 만들고, 그 달에는 그대로 쓴다."""
    f = HERE / "results" / "universe_kr.csv"; month = pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y-%m")
    old = pd.read_csv(f, dtype=str) if f.exists() else None
    if old is not None and old["month"].iloc[0] == month:
        return old
    err = []
    for src in ("krx", "naver"):
        try:
            if src == "krx":
                import FinanceDataReader as fdr
                t = fdr.StockListing("KRX")
            else:
                sys.path.insert(0, str(ROOT))
                from naver_listing import naver_kr_listing
                t = naver_kr_listing()
            t = common_stocks(t).assign(month=month, source=src); t.to_csv(f, index=False)
            print("한국 목록 새로 만듦:", src, len(t), "| 새로 들어옴", len(set(t["code"]) - set(old["code"])) if old is not None else "-", "빠짐", len(set(old["code"]) - set(t["code"])) if old is not None else "-", flush=True)
            return t
        except Exception as e:
            err.append(f"{src}: {str(e)[:120]}")
    if old is None:
        raise RuntimeError("한국 목록을 만들지 못함: " + " / ".join(err))
    print("::warning::한국 목록을 새로 받지 못해 지난달 목록 사용:", " / ".join(err), flush=True)
    return old


def universe():
    """us/kr 종목표: symbol(야후), name, sector, industry, added(편입일, 지금은 쓰지 않음). 미국은 S&P 1500, 한국은 코스피·코스닥 보통주 전체."""
    try:
        us = sp1500(); us.to_csv(HERE / "results" / "universe_us.csv", index=False)
    except Exception as e:                                        # 위키백과 장애·표 형식 변경 때는 마지막 목록을 쓴다
        us = pd.read_csv(HERE / "results" / "universe_us.csv"); print("::warning::S&P 1500 목록을 새로 받지 못해 저장된 목록 사용:", str(e)[:150], flush=True)
    import sector_strength as S                                   # 기존 섹터 분류를 읽기만 한다
    kr = korea()
    ksic = json.loads((ROOT / "docs/data/sector_map_kr.json").read_text())["industry"]
    sec = S.kr_sector_map(set(kr["code"]), fetch=False)
    kr = pd.DataFrame({"symbol": kr["code"] + kr["market"].map({"KOSPI": ".KS", "KOSDAQ": ".KQ"}), "name": kr["name"],
                       "sector": fill_sector([sec.get(c, {}) for c in kr["code"]], kr["code"].map(ksic)), "industry": kr["code"].map(ksic), "added": pd.NaT})
    DATA.mkdir(exist_ok=True)
    us.to_csv(DATA / "uni_us.csv", index=False); kr.to_csv(DATA / "uni_kr.csv", index=False)
    return us, kr


def chart(sym, p1, p2):
    for k in range(5):
        r = requests.get(f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d&includeAdjustedClose=true&events=split", headers=UA, timeout=60)
        if r.status_code == 200:
            break
        if r.status_code in (400, 404):
            return None
        time.sleep(3 * (k + 1))
    else:
        raise RuntimeError(f"{sym} HTTP {r.status_code}")
    j = r.json()["chart"]["result"]
    if not j or "timestamp" not in j[0]:
        return None
    j = j[0]; q = j["indicators"]["quote"][0]
    d = pd.to_datetime(j["timestamp"], unit="s", utc=True).tz_convert(j["meta"]["exchangeTimezoneName"]).tz_localize(None).normalize()
    f = pd.DataFrame({"adj": j["indicators"]["adjclose"][0]["adjclose"], "close": q["close"], "vol": q["volume"]}, index=d, dtype=float)
    return finish(f[~f.index.duplicated(keep="last")], j["meta"], (j.get("events") or {}).get("splits") or {})


def finish(f, meta, splits):
    """당일 한국 종가 채우기, 거래대금, 그날의 실제 주가(raw: 이후 액면분할·병합을 되돌린 값)."""
    tz = meta["exchangeTimezoneName"]
    if tz == "Asia/Seoul" and meta.get("regularMarketTime") and len(f) and np.isnan(f["close"].iloc[-1]):
        t = pd.Timestamp(meta["regularMarketTime"], unit="s", tz="UTC").tz_convert(tz)     # 야후는 당일 종가 칸을 비워 두고 확정가를 meta 에 준다
        if t.tz_localize(None).normalize() == f.index[-1] and (t.hour, t.minute) >= (15, 30):
            f.loc[f.index[-1], ["adj", "close"]] = float(meta["regularMarketPrice"])
    raw = f["close"].copy()
    for x in splits.values():
        d = pd.Timestamp(x["date"], unit="s", tz="UTC").tz_convert(tz).tz_localize(None).normalize()
        raw[raw.index < d] *= x["numerator"] / x["denominator"]
    return pd.DataFrame({"adj": f["adj"], "val": f["close"] * f["vol"], "raw": raw})


def prices(market, mode):
    u = pd.read_csv(DATA / f"uni_{market}.csv")
    p1, p2 = (820454400, int(DEV_END.timestamp())) if mode == "dev" else (int(time.time()) - 610 * 86400, int(time.time()))
    syms = list(u.symbol)
    if mode == "now":                                             # 목록에서 빠진 종목도 기록 채점용으로 계속 받는다
        from .track import known
        syms += sorted(known(market) - set(syms))
    with ThreadPoolExecutor(8) as ex:
        got = dict(zip(syms, ex.map(lambda s: chart(s, p1, p2), syms)))
    if mode == "now":                                             # 일시적으로 비어 온 종목은 한 번 더 받는다
        for s in [s for s, f in got.items() if f is None][:60]:
            time.sleep(1); got[s] = chart(s, p1, p2)
    miss = [s for s, f in got.items() if f is None]
    if mode == "now" and sum(got[s] is None for s in u.symbol) > .05 * len(u):
        raise RuntimeError(f"{market} 시세를 못 받은 종목이 5%를 넘어 중단: {len(miss)}")
    ok = {s: f for s, f in got.items() if f is not None}
    out = {k: pd.DataFrame({s: f[k] for s, f in ok.items()}).sort_index().astype("float64") for k in ("adj", "val", "raw")}
    if mode == "dev":
        assert out["adj"].index.max() < DEV_END
    pd.to_pickle(out, DATA / f"px_{market}_{mode}.pkl")
    print(market, mode, out["adj"].shape, out["adj"].index[0].date(), out["adj"].index[-1].date(), "자료 없음", len(miss), miss[:12], flush=True)


def french():
    for k, n in FRENCH.items():
        z = requests.get(f"https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/{n}_CSV.zip", headers=UA, timeout=90)
        z.raise_for_status()
        zf = zipfile.ZipFile(io.BytesIO(z.content)); lines = zf.read(zf.namelist()[0]).decode("latin1").splitlines()
        h = next(i for i, x in enumerate(lines) if "alue Weight" in x); head = [c.strip() for c in lines[h + 1].split(",")]
        rows = []
        for x in lines[h + 2:]:                                   # 첫 표(시가총액 가중)만
            if not re.match(r"\s*\d{6,8}\s*,", x):
                break
            rows.append([c.strip() for c in x.split(",")])
        d = pd.DataFrame(rows, columns=["d"] + head[1:]).set_index("d").astype(float)
        d = d.where(d > -99) / 100
        d.index = pd.to_datetime(d.index, format="%Y%m%d") if len(d.index[0]) == 8 else pd.to_datetime(d.index, format="%Y%m") + pd.offsets.MonthEnd(0)
        d = d[d.index <= DEV_END]; d.to_pickle(DATA / f"{k}.pkl")
        print(k, d.shape, d.index[0].date(), d.index[-1].date(), "결측", int(d.isna().sum().sum()), flush=True)


if __name__ == "__main__":
    m = sys.argv[1] if len(sys.argv) > 1 else "all"
    us, kr = universe(); print("종목", len(us), len(kr), "섹터없음", us.sector.isna().sum(), kr.sector.isna().sum(), "산업수", us.industry.nunique(), kr.industry.nunique(), "편입일 없음", us.added.isna().sum(), flush=True)
    if m in ("dev", "all"):
        french()
    for mode in ("dev", "now"):
        if m in (mode, "all"):
            for mk in ("us", "kr"):
                prices(mk, mode)
