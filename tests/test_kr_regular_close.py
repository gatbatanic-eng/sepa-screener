import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import pandas as pd

import kr_regular_close as rc

ROOT = Path(__file__).resolve().parents[1]
D = pd.to_datetime(["2026-09-11", "2026-12-18", "2026-12-21"])
LATE = datetime(2026, 12, 21, 20, 30, tzinfo=rc.KST)


def naver():       # 현대차 실제 값: 네이버 종가·고가에 애프터마켓 가격이 섞임
    return pd.DataFrame({"Open": [250000, 269500, 273500], "High": [255000, 278500, 320500], "Low": [249000, 263500, 273500],
                         "Close": [251000, 274500, 320000], "Volume": [1, 649515, 2311283]}, index=D)


def yahoo(days=D[1:]):
    f = pd.DataFrame({"Open": [269500.0, 273500], "High": [278500.0, 314000], "Low": [263500.0, 273500], "Close": [272500.0, 314000]}, index=D[1:])
    return f.loc[days]


class RegularCloseTest(unittest.TestCase):
    def run_merge(self, y, now=LATE, broker=lambda day: {}):
        return rc.merge_regular(naver(), y, "005380", now, broker)

    def test_copies_are_identical(self):
        source = (ROOT / "kr_regular_close.py").read_text(encoding="utf-8")
        for p in ("screener", "technical_signals", "range_vrebound/src/data"):
            self.assertEqual((ROOT / p / "kr_regular_close.py").read_text(encoding="utf-8"), source, p)

    def test_replaces_only_after_start(self):
        out = self.run_merge(yahoo())
        self.assertEqual(out.Close.tolist(), [251000, 272500, 314000])
        self.assertEqual(out.High.tolist(), [255000, 278500, 314000])
        self.assertEqual(out.Volume.tolist(), [1, 649515, 2311283])
        self.assertEqual(naver().Close.iloc[-1], 320000)

    def test_change_column_follows_new_close(self):
        f = naver().assign(Change=[0.01, 0.02, 0.1657])
        out = rc.merge_regular(f, yahoo(), "005380", LATE, lambda day: {})
        self.assertEqual(out.Change.iloc[0], 0.01)
        self.assertAlmostEqual(out.Change.iloc[-1], 314000 / 272500 - 1)       # 정규장 +15.2%

    def test_split_scale_follows_naver(self):
        out = self.run_merge(yahoo() * 5)
        self.assertEqual([round(x) for x in out.Close], [251000, 272500, 314000])

    def test_missing_last_day_uses_broker_then_early_naver_then_drops(self):
        y = yahoo(D[1:2])
        out = self.run_merge(y, broker=lambda day: {"005380": 314000.0} if day == "2026-12-21" else {})
        self.assertEqual((out.Close.iloc[-1], out.attrs["krCloseBasis"]), (314000, "broker"))
        out = self.run_merge(y, now=datetime(2026, 12, 21, 15, 50, tzinfo=rc.KST))
        self.assertEqual((out.Close.iloc[-1], out.attrs["krCloseBasis"]), (320000, "before-after-market"))
        for now in (LATE, datetime(2026, 12, 22, 9, 30, tzinfo=rc.KST)):
            out = self.run_merge(y, now=now)
            self.assertEqual((str(out.index[-1].date()), out.attrs["krCloseBasis"]), ("2026-12-18", "dropped"))

    def test_missing_middle_day_is_counted(self):
        self.assertEqual(self.run_merge(yahoo(D[2:])).attrs["krAfterMarketBars"], 1)

    def test_parse_chart_fills_last_day_from_meta(self):
        ts = lambda d: int(datetime.fromisoformat(d + "+09:00").timestamp())
        body = {"timestamp": [ts("2026-12-18T09:00"), ts("2026-12-21T09:00")], "indicators": {"quote": [{"open": [1, None], "high": [3, None], "low": [1, None], "close": [2, None]}]},
                "meta": {"regularMarketTime": ts("2026-12-21T15:30"), "regularMarketPrice": 5, "regularMarketDayHigh": 6, "regularMarketDayLow": 4}}
        f = rc.parse_chart({"chart": {"result": [body]}})
        self.assertEqual((len(f), f.Close.iloc[-1], f.High.iloc[-1]), (2, 5, 6))
        body["meta"]["regularMarketTime"] = ts("2026-12-21T11:00")          # 장중 값은 종가로 쓰지 않는다
        self.assertEqual(len(rc.parse_chart({"chart": {"result": [body]}})), 1)
        self.assertTrue(rc.parse_chart({"chart": {"result": None}}).empty)

    def chart(self, **meta):       # 새벽 실행: 12-21 일봉은 비어 있고 확정가는 meta에만 있다
        ts = lambda d: int(datetime.fromisoformat(d + "+09:00").timestamp())
        meta["regularMarketTime"] = ts(meta["regularMarketTime"])
        quote = {"open": [269500, None], "high": [278500, None], "low": [263500, None], "close": [272500, None]}
        return {"chart": {"result": [{"timestamp": [ts("2026-12-18T09:00"), ts("2026-12-21T09:00")], "indicators": {"quote": [quote]}, "meta": meta}]}}

    def test_final_price_is_used_without_day_high_low(self):
        for extra in ({}, {"regularMarketDayHigh": 0, "regularMarketDayLow": 0}):
            y = rc.parse_chart(self.chart(regularMarketTime="2026-12-21T15:30", regularMarketPrice=314000, **extra))
            out = self.run_merge(y, now=datetime(2026, 12, 22, 3, 16, tzinfo=rc.KST))
            self.assertEqual((str(out.index[-1].date()), out.Close.iloc[-1], out.attrs["krCloseBasis"]), ("2026-12-21", 314000, "regular"))
            self.assertEqual((out.Open.iloc[-1], out.High.iloc[-1], out.Low.iloc[-1]), (273500, 320500, 273500))   # 고가·저가는 네이버 값을 쓴다

    def test_clock_already_moved_to_next_morning(self):
        y = rc.parse_chart(self.chart(regularMarketTime="2026-12-22T00:00", regularMarketPrice=314000, regularMarketDayHigh=1, regularMarketDayLow=1))
        self.assertEqual((str(y.index[-1].date()), y.Close.iloc[-1], len(y)), ("2026-12-21", 314000, 2))
        self.assertTrue(pd.isna(y.High.iloc[-1]))                             # 다음 날 고가·저가를 전날에 붙이지 않는다

    def test_intraday_price_is_never_a_close(self):
        self.assertEqual(len(rc.parse_chart(self.chart(regularMarketTime="2026-12-21T11:00", regularMarketPrice=314000))), 1)
        self.assertEqual(len(rc.parse_chart(self.chart(regularMarketTime="2026-12-22T11:00", regularMarketPrice=314000))), 1)

    def test_index_us_and_old_frames_never_call_network(self):
        with mock.patch.object(rc, "fetch_yahoo", side_effect=AssertionError):
            for code in ("KS11", "AAPL", "US500"):
                self.assertEqual(rc.regular_close(naver(), code).Close.iloc[-1], 320000)
            self.assertEqual(len(rc.regular_close(naver().iloc[:1], "005380")), 1)

    def test_broker_file_must_be_same_day(self):
        import json, tempfile
        for made, n in (("2026-12-21T16:30:00+09:00", 1), ("2026-12-22T09:30:00+09:00", 0), ("2026-12-21T11:00:00+09:00", 0)):
            with tempfile.TemporaryDirectory() as t:
                p = Path(t) / "docs/market/money_flow"; p.mkdir(parents=True)
                (p / "20261221.json").write_text(json.dumps({"generatedAt": made, "stockUniverse": [{"code": "005380", "close": 314000}]}), encoding="utf-8")
                rc.broker_closes.cache_clear()
                with mock.patch.object(rc, "__file__", str(Path(t) / "x.py")):
                    self.assertEqual(len(rc.broker_closes("2026-12-21")), n)
        rc.broker_closes.cache_clear()


if __name__ == "__main__":
    unittest.main()
