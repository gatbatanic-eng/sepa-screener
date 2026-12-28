"""아침 예측(개장 전 한국장) 규칙 검증."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from forecast import config, morning, morning_model as mm

DAYS = [d.date().isoformat() for d in pd.bdate_range("2022-01-03", "2027-01-29")]
CFG = {"targets": [{"symbol": "^KS11", "name": "코스피", "market": "kr", "group": "index"},
                   {"symbol": "AAA.KS", "name": "가나", "market": "kr", "group": "stock"},
                   {"symbol": "^GSPC", "name": "S&P500", "market": "us", "group": "index"}]}


def at(text):
    return dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc)


def world(kr_drop=(), us_drop=()):
    """간밤 미국장의 절반만큼 한국 시가가 따라 움직이는 가상 시장."""
    rng = np.random.default_rng(7)
    us_ret = rng.normal(0, 0.01, len(DAYS))
    bars = {}
    for j, s in enumerate(mm.US):
        r = us_ret * (-4 if s == "^VIX" else 1) + rng.normal(0, 0.002, len(DAYS))
        c = pd.Series(100 * np.exp(np.cumsum(r)), DAYS)
        bars[s] = pd.DataFrame({"Open": c, "Close": c}).drop(list(us_drop))
    for s in ("^KS11", "AAA.KS"):
        gap = 0.5 * np.concatenate([[0], us_ret[:-1]])
        day = rng.normal(0, 0.006, len(DAYS))
        close = 1000 * np.exp(np.cumsum(gap + day))
        prev = np.concatenate([[1000], close[:-1]])
        bars[s] = pd.DataFrame({"Open": prev * np.exp(gap), "Close": close}, DAYS).drop(list(kr_drop))
    return bars


def fetcher(bars):
    return lambda symbols: {s: bars[s][bars[s].index <= last] for s, last in symbols.items() if s in bars}


class TimeTest(unittest.TestCase):
    def test_only_between_us_close_and_korean_open(self):
        for now, want in {"2026-12-28T21:29": None, "2026-12-28T21:47": "2026-12-29", "2026-12-28T23:59": "2026-12-29",
                          "2026-12-29T00:00": None, "2027-01-01T22:00": None, "2027-01-02T22:00": None,
                          "2027-01-03T22:00": "2027-01-04"}.items():
            self.assertEqual(morning.target_day(at(now)), want, now)

    def test_last_us_session(self):
        self.assertEqual(morning.last_us("2026-12-28"), "2026-12-25")
        self.assertEqual(morning.last_us("2026-12-29"), "2026-12-28")


class ModelTest(unittest.TestCase):
    def rows(self, bars, day=None):
        us = pd.DataFrame({s: bars[s]["Close"] for s in mm.US}).dropna()
        return mm.features(bars["^KS11"], us, day)

    def test_same_day_us_session_is_not_used(self):
        bars = world()
        before = self.rows(bars)
        for s in mm.US:                                 # 12/22 미국장은 12/22 한국장보다 늦게 끝난다
            bars[s].loc["2026-12-22":] *= 3
        after = self.rows(bars)
        pd.testing.assert_frame_equal(before.loc[:"2026-12-22"], after.loc[:"2026-12-22"])
        self.assertNotAlmostEqual(before.at["2026-12-23", "^GSPC"], after.at["2026-12-23", "^GSPC"])

    def test_unopened_day_matches_later_history(self):
        bars, x = world(), [*mm.FEATURES, "vol"]
        cut = {s: b[b.index < "2026-12-22"] for s, b in bars.items()}
        np.testing.assert_allclose(self.rows(cut, "2026-12-22").loc["2026-12-22", x].astype(float), self.rows(bars).loc["2026-12-22", x].astype(float))

    def test_us_moves_add_up_over_korean_holidays(self):
        bars = world(kr_drop=("2026-12-22", "2026-12-23"))
        c = bars["^SOX"]["Close"]
        self.assertAlmostEqual(self.rows(bars).at["2026-12-24", "^SOX"], np.log(c["2026-12-23"] / c["2026-12-18"]))

    def test_no_new_us_session_is_not_usable(self):
        rows = self.rows(world(us_drop=("2026-12-22",)))
        self.assertFalse(rows.at["2026-12-23", "fresh"])
        self.assertNotIn("2026-12-23", mm.usable(rows).index)

    def test_replay_ignores_the_future_and_finds_the_planted_signal(self):
        rows = mm.usable(self.rows(world()))
        full = mm.replay(rows, "open")
        cut = mm.replay(rows[rows.index < "2026-01-01"], "open")
        self.assertEqual(full[:len(cut)], cut)
        right = np.mean([(r["pUp"] > 0.5) == (r["actual"] > 0) for r in full])
        self.assertGreater(right, 0.85)
        self.assertAlmostEqual(np.mean([r["raw"][0] <= r["actual"] <= r["raw"][2] for r in full]), 0.8, delta=0.06)

    def test_probability_matches_direction_of_middle(self):
        for r in mm.replay(mm.usable(self.rows(world())), "close")[:300]:
            if abs(r["pUp"] - 0.5) > 0.01:
                self.assertEqual(r["pUp"] > 0.5, r["raw"][1] > 0)


class ScoreTest(unittest.TestCase):
    item = {"day": "2026-12-22", "basis": "2026-12-21", "h": "open"}
    bars = pd.DataFrame({"Open": [10., 11., 12.], "Close": [10., 12., 13.]}, ["2026-12-21", "2026-12-22", "2026-12-23"])

    def test_open_and_close_use_previous_close(self):
        s = list(self.bars.index)
        self.assertAlmostEqual(morning.actual(self.item, self.bars, s, "2026-12-23")["actual"], np.log(1.1))
        self.assertAlmostEqual(morning.actual({**self.item, "h": "close"}, self.bars, s, "2026-12-23")["actual"], np.log(1.2))

    def test_waits_voids_and_unavailable(self):
        s, day = list(self.bars.index), "2026-12-23"
        self.assertIsNone(morning.actual(self.item, self.bars[:1], s[:1], day))
        self.assertEqual(morning.actual(self.item, self.bars, [s[0], s[2]], day)["reason"], "한국 휴장")
        self.assertEqual(morning.actual({**self.item, "basis": "2026-12-18"}, self.bars, s, day)["status"], "void")
        self.assertIsNone(morning.actual(self.item, self.bars[:1], s, day))
        self.assertEqual(morning.actual(self.item, self.bars.drop("2026-12-22"), s, day)["status"], "unavailable")

    def test_unchanged_price_is_not_a_direction_miss(self):
        p = {"raw": [-1, 0.1, 1], "band": [-1, 0.1, 1], "simple": [-1, 0, 1], "pUp": 0.72, "pBase": 0.5}
        self.assertIsNone(morning.score_row(p, 0.0)["right"])
        self.assertTrue(morning.score_row(p, 0.5)["right"])
        self.assertEqual([morning.strength(v) for v in (0.5, 0.46, 0.44, 0.38, 0.7, 1.0)], [0, 0, 1, 2, 3, 3])


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def go(self, now, bars):
        return morning.run(at(now), self.root, fetcher(bars), CFG)

    def records(self):
        return sorted(p.stem for p in (self.root / "research/forecast/morning/records").glob("*.json"))

    def test_records_once_then_scores_after_close(self):
        bars = world()
        view = self.go("2026-12-21T21:47", bars)
        self.assertEqual((view["day"], view["basis"], view["usDate"], len(view["items"])), ("2026-12-22", "2026-12-21", "2026-12-21", 4))
        self.assertTrue(all(i["market"] == "kr" and len(i["reasons"]) == 5 for i in view["items"]))
        path = self.root / "research/forecast/morning/records/2026-12-22.json"
        before = path.read_bytes()
        self.go("2026-12-21T22:37", bars)
        self.assertEqual(self.go("2026-12-22T05:17", bars)["live"]["index:close"]["n"], 0)    # 장중에는 채점하지 않는다
        view = self.go("2026-12-22T10:47", bars)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual((self.records(), view["live"]["index:close"]["n"], view["live"]["stock:open"]["n"]), (["2026-12-22"], 1, 1))
        self.assertEqual(view["items"][0]["result"]["status"], "complete")
        self.assertEqual(view["recent"][0]["n"], 2)

    def test_never_records_after_open_and_reports_the_miss(self):
        bars = world()
        self.go("2026-12-21T21:47", bars)
        self.go("2026-12-23T00:05", bars)
        view = self.go("2026-12-23T21:47", bars)
        self.assertEqual(self.records(), ["2026-12-22", "2026-12-24"])
        self.assertEqual(view["missed"], ["2026-12-23"])

    def test_us_holiday_or_late_us_price_is_not_recorded(self):
        bars = world(us_drop=("2026-12-22",))
        self.go("2026-12-21T21:47", bars)
        view = self.go("2026-12-22T21:47", bars)
        self.assertIn("미국 휴장", view["notMade"]["reason"])
        self.assertEqual((self.records(), self.go("2026-12-23T10:47", bars)["missed"]), (["2026-12-22"], []))

    def test_one_late_us_index_blocks_the_forecast(self):
        bars = world()
        bars["^SOX"] = bars["^SOX"].drop("2026-12-21")
        self.assertEqual(self.go("2026-12-21T21:47", bars)["items"], [])

    def test_korean_holiday_forecast_is_not_scored(self):
        bars = world(kr_drop=("2026-12-22",))
        self.go("2026-12-21T21:47", bars)
        view = self.go("2026-12-23T10:47", bars)
        self.assertEqual((view["items"][0]["result"]["reason"], view["live"]["index:close"]["n"]), ("한국 휴장", 0))

    def test_failures_do_not_block_others(self):
        bars = world()
        del bars["AAA.KS"]
        view = self.go("2026-12-21T21:47", bars)
        self.assertEqual(({i["symbol"] for i in view["items"]}, view["skipped"][0]["symbol"]), ({"^KS11"}, "AAA.KS"))

    def test_total_failure_keeps_going(self):
        self.assertEqual(self.go("2026-12-21T21:47", {})["notMade"]["reason"], "가격 수집 실패")


if __name__ == "__main__":
    unittest.main()
