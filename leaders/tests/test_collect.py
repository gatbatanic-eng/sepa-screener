import numpy as np
import pandas as pd
import pytest
from leaders import collect as C, engine as E

TS = lambda s: int(pd.Timestamp(s, tz="Asia/Seoul").timestamp())


def frame(last=np.nan):
    return pd.DataFrame({"adj": [500., 510., last], "close": [500., 510., last], "vol": [10., 10., 10.]}, pd.to_datetime(["2026-12-22", "2026-12-23", "2026-12-24"]))


def test_today_close_is_filled_only_after_market_close():
    m = {"exchangeTimezoneName": "Asia/Seoul", "regularMarketPrice": 520., "regularMarketTime": TS("2026-12-24 15:30:03")}
    f = C.finish(frame(), m, {}); assert f["adj"].iloc[-1] == 520 and f["val"].iloc[-1] == 5200
    assert np.isnan(C.finish(frame(), {**m, "regularMarketTime": TS("2026-12-24 14:10")}, {})["adj"].iloc[-1])
    assert np.isnan(C.finish(frame(), {**m, "regularMarketTime": TS("2026-12-23 15:30:03")}, {})["adj"].iloc[-1])


def test_raw_price_undoes_later_split():
    m = {"exchangeTimezoneName": "Asia/Seoul"}
    f = C.finish(frame(520.), m, {"x": {"date": TS("2026-12-23 09:00"), "numerator": 5., "denominator": 1.}})
    assert f["raw"].tolist() == [2500, 510, 520]                    # 분할 전 실제 주가는 2,500원 -> 동전주가 아니다


def test_common_stocks_filter():
    n = 1900; t = pd.DataFrame({"Code": [f"{i:05d}0" for i in range(n)], "Name": "회사", "Market": ["KOSPI", "KOSDAQ GLOBAL"] * (n // 2)})
    x = pd.DataFrame({"Code": ["999995", "999990", "999980"], "Name": ["우선주", "하나스팩1호", "코넥스사"], "Market": ["KOSPI", "KOSDAQ", "KONEX"]})
    r = C.common_stocks(pd.concat([t, x])); assert len(r) == n and set(r["market"]) == {"KOSPI", "KOSDAQ"}
    with pytest.raises(ValueError):
        C.common_stocks(t.head(100))


def test_penny_stocks_are_excluded():
    d = pd.bdate_range("2026-01-01", periods=40); one = lambda v: pd.DataFrame({s: v if np.isscalar(v) else v[s] for s in "abc"}, index=d)
    px = {"adj": one(100.), "val": one(5e9), "raw": one({"a": 999., "b": 1000., "c": 5000.})}
    ok = E.prepare(px, pd.DataFrame({"symbol": list("abc"), "added": pd.NaT}), "kr")[2]
    assert ok.iloc[-1].tolist() == [False, True, True]


def test_missing_sector_follows_official_majority_or_stays_empty():
    k = lambda s, src="krx": {"sector": s, "source": src}
    got = C.fill_sector([k("음식료"), k("음식료"), k("유통"), {}, {}, k("추정", "ksic"), {}], ["식품", "식품", "식품", "식품", "가구", "가구", None])
    assert got[3] == "음식료" and pd.isna(got[4]) and pd.isna(got[6])


def test_sp1500_strips_footnotes_and_keeps_larger_index():
    n = {500: 503, 400: 400, 600: 603}
    def get(k):
        s = ["BRK.B" if i == 0 and k == 500 else "DUP" if i == 1 and k != 600 else f"S{k}X{i}" for i in range(n[k])]
        return pd.DataFrame({"Symbol": s, "Security": "회사[3]", "GICS Sector": "Energy", "GICS Sub-Industry": "Steel[25]"})
    u = C.sp1500(get)
    assert len(u) == 1505 and u["symbol"][0] == "BRK-B" and set(u["industry"]) == {"Steel"} and set(u["name"]) == {"회사"}
    assert u.set_index("symbol")["size"]["DUP"] == "대형"
    with pytest.raises(ValueError):
        C.sp1500(lambda k: get(k).head(100))
