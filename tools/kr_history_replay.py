"""한국 세파 기록(2026-09-14~)을 그날 명단과 그날까지의 가격으로 다시 계산한다. 실제 기록 파일은 읽기만 한다.

variant naver  : 네이버 일봉 그대로(애프터마켓 가격이 섞임). 실제 기록이 재현되는지 보는 확인용.
variant regular: 정규장 종가. 결과는 research/kr_regular/ 에 따로 저장한다.
신호와 성과는 운영 코드(screening.run_screening, research_tracker.process)를 그대로 쓴다. 판정 코드는 오늘 버전이다."""
import gzip, json, logging, sys, time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import pandas as pd

import kr_regular_close as rc
import research_tracker as rt
import screening
from generate_dashboard import COLUMN_MAP

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "research" / "kr_regular"
FIRST, LAST = "2026-09-14", "2026-12-21"
SPAN = pd.Timedelta(days=screening.HISTORY_CALENDAR_DAYS)
FR, IDX, DAYS = {}, {}, {}


def load_days():
    state = json.loads((ROOT / "research" / "kr.json").read_text())
    out = {}
    for d in state["days"].values():
        if FIRST <= d["date"] <= LAST:
            j = json.loads(gzip.open(ROOT / "research" / "snapshots" / "kr" / f"{d['date']}-{d['snapshot']}.json.gz").read())
            out[d["date"]] = [{k: r.get(k) for k in ("code", "name", "market", "marcap")} for r in j["rows"]]
    return dict(sorted(out.items()))


def get(item):
    code, market = item
    start = str((pd.Timestamp(FIRST) - SPAN).date())
    for i in range(3):
        try:
            raw = screening._fetch_price_history(code, start, market).sort_index()
            raw = raw[~raw.index.duplicated(keep="last")]
            return code, raw, rc.regular_close(raw, code, market)
        except Exception as exc:  # noqa: BLE001
            err = exc
            time.sleep(1 + i)
    print("@ 가격 실패", code, repr(err)[:100])
    return code, None, None


def one(args):
    variant, day = args
    logging.disable(logging.CRITICAL)
    end = pd.Timestamp(day)
    cut = lambda f: f.loc[(f.index >= end - SPAN) & (f.index <= end)]
    rows = DAYS[day]
    listing = pd.DataFrame({"Code": [r["code"] for r in rows], "Name": [r["name"] for r in rows], "Market": [r["market"] for r in rows],
                            "Marcap": [r["marcap"] or 1 for r in rows], "Amount": range(len(rows), 0, -1)})
    listing["Amount"] = listing["Amount"].astype(float) * 1e9
    def fetch(code, start, market=None):
        if code in IDX:
            return cut(IDX[code])
        f = FR[variant].get(code)
        if f is None or cut(f).empty:
            raise RuntimeError("가격 없음")
        return cut(f)
    screening.fetch_stock_listing = lambda m: listing.copy()
    screening.enrich_kr_listing_market_data = lambda l: l
    screening.fetch_price_history = fetch
    frame = screening.run_screening("KR", screening.TOP_N_DEFAULT, 1)
    out = json.loads(frame.rename(columns=COLUMN_MAP).to_json(orient="records", force_ascii=False))
    for r in out:
        r["code"] = str(r["code"]).zfill(6)
        f = FR[variant].get(r["code"])
        f = cut(f) if f is not None else None
        r["priceAsOf"] = str(f.dropna(subset=["Close"]).index.max())[:10] if f is not None and len(f) else None
    return variant, day, out


def main():
    global DAYS
    DAYS = load_days()
    items = sorted({(r["code"], r["market"]) for rows in DAYS.values() for r in rows})
    items = list({c: (c, m) for c, m in items}.values())
    print("@ 거래일", len(DAYS), "종목", len(items))
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(get, items))
    FR["naver"] = {c: a for c, a, _ in got if a is not None}
    FR["regular"] = {c: b for c, _, b in got if b is not None}
    kept = {c: b.attrs.get("krAfterMarketBars", 0) for c, b in FR["regular"].items() if b.attrs.get("krAfterMarketBars", 0)}
    print("@ 정규장 값이 없어 네이버 가격이 남은 종목", len(kept), sorted(kept.items(), key=lambda x: -x[1])[:12])
    start = str((pd.Timestamp(FIRST) - SPAN).date())
    for name, code, sym in (("KOSPI", screening.KOSPI_INDEX_CODE, "^KS11"), ("KOSDAQ", screening.KOSDAQ_INDEX_CODE, "^KQ11")):
        IDX[code] = screening._fetch_price_history(code, start, name).sort_index()
        y = screening._download_yahoo_history(sym, "2026-09-01")
        j = pd.concat([IDX[code].Close, y.Close], axis=1, keys=["n", "y"]).dropna().loc[FIRST:LAST]
        print("@ 지수", name, "21일", IDX[code].Close.get(pd.Timestamp(LAST)), "야후와 최대 차이%", round(float((j.n / j.y - 1).abs().max() * 100), 3), len(j))
    cfg = screening.SEPA_CFG
    strategy = {"config": asdict(cfg), "source": {}}
    done, t = {}, time.time()
    with ProcessPoolExecutor(4) as pool:                      # fork: 가격 표를 다시 보내지 않는다
        for v, d, rows in pool.map(one, [(v, d) for d in DAYS for v in ("naver", "regular")]):
            done[(v, d)] = rows
    print("@ 다시 계산", len(done), "건", round(time.time() - t), "초")
    bench = {"KOSPI": rt.series_prices(IDX[screening.KOSPI_INDEX_CODE].Close), "KOSDAQ": rt.series_prices(IDX[screening.KOSDAQ_INDEX_CODE].Close)}
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path("/tmp/replay")
    for v in ("naver", "regular"):
        prices = {c: rt.series_prices(f.Close) for c, f in FR[v].items()}
        state = {}
        for d in DAYS:
            upto = lambda s: {k: x for k, x in s.items() if k <= d}
            payload = {"schemaVersion": 1, "market": "kr", "rows": done[(v, d)], "prices": {c: upto(p) for c, p in prices.items()},
                       "benchmarks": {k: upto(b) for k, b in bench.items()}, "strategy": strategy, "strategyId": rt.digest(strategy),
                       "strategySeriesId": rt.strategy_series_id(strategy), "recordedAt": f"{d}T11:00:00+00:00", "sourceCommit": rt.source_commit(), "runId": None}
            rt.process(payload, state, tmp / v)
        keep = ("code", "name", "group", "date", "benchmark", "originalClose", "outcomes")
        res = {"priceBasis": v, "from": FIRST, "to": LAST, "days": len(state["days"]), "signals": [{k: s[k] for k in keep} for s in state["signals"]],
               "flags": {d: {r["code"]: [r.get("close"), r.get("trendOk"), r.get("setupReady"), r.get("entryState"), r.get("exitState"), r.get("rsScore"), r.get("status")] for r in done[(v, d)]} for d in DAYS}}
        (OUT / f"{v}.json.gz").write_bytes(gzip.compress(json.dumps(res, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0))
        print("@", v, "신호", len(state["signals"]))


if __name__ == "__main__":
    main()
