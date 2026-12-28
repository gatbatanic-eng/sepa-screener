"""예측 시스템 검증 (네트워크 불필요)."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from forecast import calibrate, config, main, model, prices, record, score

UTC = dt.timezone.utc


def at(text):
    return dt.datetime.fromisoformat(text).replace(tzinfo=UTC)


def series(end="2026-12-18", n=1200, seed=1, drop=()):
    days = [d for d in pd.bdate_range(end=end, periods=n).strftime("%Y-%m-%d") if d not in drop]
    r = np.random.default_rng(seed).normal(0.0003, 0.012, len(days))
    return pd.Series(1000 * np.exp(np.cumsum(r)), index=days)


CFG = {"targets": [
    {"symbol": "^KS11", "name": "코스피", "market": "kr", "group": "index"},
    {"symbol": "^GSPC", "name": "S&P500", "market": "us", "group": "index"},
    {"symbol": "AAA", "name": "가", "market": "us", "group": "stock"},
]}


def fetcher(data):
    def fetch(symbols, now):
        out = {}
        for s, market in symbols.items():
            if s in data:
                out[s] = data[s][data[s].index <= record.last_close(market, now)]
        return out
    return fetch


class ModelTest(unittest.TestCase):
    def test_future_data_does_not_change_past_forecast(self):
        s = series()
        changed = s.copy()
        changed.iloc[1001:] *= 5
        for h in config.HORIZONS:
            self.assertEqual(model.forecast_at(s.iloc[:1001], h), model.forecast_at(s, h, 1000))
            self.assertEqual(model.forecast_at(s, h, 1000), model.forecast_at(changed, h, 1000))

    def test_replay_equals_forecast_at(self):
        s = series()
        row = model.replay(s, 20)[-1]
        self.assertEqual(row["raw"], model.forecast_at(s, 20, row["pos"])["raw"])

    def test_scale_uses_spec_mix(self):
        s = series()
        r2 = np.log(s).diff() ** 2
        want = np.sqrt((0.6 * r2.ewm(span=30).mean().iloc[-1] + 0.4 * r2.mean()) * 20)
        self.assertAlmostEqual(model.forecast_at(s, 20)["scale"], want, places=10)

    def test_short_or_flat_history_is_refused(self):
        self.assertIsNone(model.forecast_at(series(n=700), 5))
        self.assertIsNone(model.forecast_at(pd.Series(1.0, index=series().index), 5))

    def test_multiplier_keeps_middle(self):
        lo, mid, hi = model.apply_multiplier([-0.1, 0.02, 0.2], 1.5)
        self.assertAlmostEqual(lo, -0.16)
        self.assertAlmostEqual(mid, 0.02)
        self.assertAlmostEqual(hi, 0.29)

    def test_coverage_on_random_walk(self):
        rows = [r for seed in range(6) for r in model.replay(series(n=3000, seed=seed), 5)]
        hit = np.mean([score.score_item(r, r["actual"])["hitRaw"] for r in rows])
        self.assertAlmostEqual(hit, 0.8, delta=0.04)


class RecordTest(unittest.TestCase):
    def test_write_once(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.json"
            self.assertTrue(record.write_once(p, {"v": 1}))
            self.assertFalse(record.write_once(p, {"v": 2}))
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"v": 1})

    def test_last_close_waits_for_settled_price(self):
        self.assertEqual(record.last_close("kr", at("2026-12-22T08:59")), "2026-12-21")
        self.assertEqual(record.last_close("kr", at("2026-12-22T10:47")), "2026-12-22")
        self.assertEqual(record.last_close("us", at("2026-12-22T22:00")), "2026-12-21")
        self.assertEqual(record.last_close("us", at("2026-12-23T05:17")), "2026-12-22")
        self.assertEqual(record.last_close("us", at("2026-12-26T05:17")), "2026-12-25")
        self.assertEqual(record.last_close("kr", at("2026-12-27T12:00")), "2026-12-25")

    def test_records_only_between_close_and_next_open(self):
        self.assertEqual(record.choose_basis("kr", "2026-12-22", at("2026-12-22T14:17")), "2026-12-22")
        self.assertIsNone(record.choose_basis("kr", "2026-12-22", at("2026-12-23T00:30")))     # 다음 날 개장 뒤
        self.assertEqual(record.choose_basis("us", "2026-12-22", at("2026-12-23T10:47")), "2026-12-22")
        self.assertIsNone(record.choose_basis("us", "2026-12-22", at("2026-12-23T13:30")))
        self.assertEqual(record.choose_basis("kr", "2026-12-18", at("2026-12-20T12:00")), "2026-12-18")   # 주말
        self.assertIsNone(record.choose_basis("kr", "2026-12-18", at("2026-12-21T00:30")))

    def test_holiday_or_late_price_is_not_recorded(self):
        self.assertIsNone(record.choose_basis("us", "2026-12-24", at("2026-12-26T05:17")))
        self.assertIsNone(record.choose_basis("us", None, at("2026-12-26T05:17")))


class ScoreTest(unittest.TestCase):
    ITEM = {"raw": [-0.1, 0.0, 0.1], "band": [-0.12, 0.0, 0.12], "simple": [-0.2, 0.0, 0.2], "pUp": 0.6, "pBase": 0.55}

    def test_hit_need_and_big_miss(self):
        r = score.score_item(self.ITEM, 0.11)
        self.assertTrue(r["hit"])
        self.assertFalse(r["hitRaw"])
        self.assertAlmostEqual(r["need"], 1.1)
        self.assertFalse(r["bigMiss"])
        self.assertTrue(score.score_item(self.ITEM, -0.25)["bigMiss"])
        self.assertAlmostEqual(r["brier"], 0.16)

    def mature(self, close, now="2026-12-19", symbol="AAA"):
        idx = series()
        item = {"symbol": symbol, "h": 5, "basis": idx.index[-20]}
        return score.actual_return(item, close, list(idx.index), now), idx

    def test_split_adjusted_history_gives_same_return(self):
        s = series()
        a, _ = self.mature(s)
        b, _ = self.mature(s / 10)
        self.assertAlmostEqual(a["actual"], b["actual"])
        self.assertAlmostEqual(a["actual"], np.log(s.iloc[-15] / s.iloc[-20]))

    def test_missing_prices(self):
        s = series()
        self.assertEqual(self.mature(s.drop(s.index[-15]))[0]["status"], "unavailable")
        self.assertIsNone(self.mature(s.iloc[:-17])[0])            # 자료가 늦음: 다시 시도
        self.assertIsNone(self.mature(None)[0])
        self.assertEqual(self.mature(None, now="2027-03-19")[0]["status"], "unavailable")

    def test_not_matured(self):
        idx = series()
        item = {"symbol": "AAA", "h": 60, "basis": idx.index[-20]}
        self.assertIsNone(score.actual_return(item, idx, list(idx.index), "2026-12-19"))

    def test_judgement_needs_30_and_5_windows(self):
        def rows(weeks, per):
            out = []
            for w in range(weeks):
                b = pd.Timestamp("2026-01-02") + pd.Timedelta(weeks=w)
                out += [{**score.score_item(self.ITEM, 0.01), "basis": b.strftime("%Y-%m-%d"),
                         "target": (b + pd.Timedelta(days=7)).strftime("%Y-%m-%d")}] * per
            return out
        self.assertEqual(score.summarize(rows(4, 10))["status"], "thin")
        self.assertEqual(score.summarize(rows(5, 5))["status"], "thin")
        self.assertEqual(score.summarize(rows(5, 6))["status"], "ok")
        self.assertEqual(score.summarize([])["status"], "none")

    def test_overlapping_windows_are_not_counted(self):
        rows = [{"basis": f"2026-01-{d:02d}", "target": f"2026-02-{d:02d}"} for d in range(1, 20)]
        self.assertEqual(score.windows(rows), 1)


class ConfigTest(unittest.TestCase):
    def test_targets_are_valid(self):
        targets = config.load()["targets"]
        self.assertEqual(len({t["symbol"] for t in targets}), len(targets))
        self.assertEqual(sum(t["group"] == "index" for t in targets), 4)
        for t in targets:
            self.assertIn(t["group"], config.GROUPS)
            self.assertEqual(t["market"] == "kr", t["symbol"].endswith((".KS", ".KQ")) or t["symbol"] in ("^KS11", "^KQ11"))


class PriceTest(unittest.TestCase):
    def test_drops_halted_and_unfinished_days(self):
        f = pd.DataFrame({"Close": [10, 10, 11, 12], "Volume": [5, 0, 5, 5]},
                         index=pd.to_datetime(["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]))
        self.assertEqual(list(prices.clean(f, "AAA", "2026-12-17").index), ["2026-12-15", "2026-12-17"])
        self.assertEqual(len(prices.clean(f, "^KS11", "2026-12-18")), 4)


class CalibrateTest(unittest.TestCase):
    def test_step_and_total_limits(self):
        self.assertAlmostEqual(calibrate.step(1.0, [3.0] * 40), 1.1)
        self.assertAlmostEqual(calibrate.step(1.0, [0.1] * 40), 0.9)
        self.assertAlmostEqual(calibrate.step(1.45, [3.0] * 40), 1.5)
        self.assertAlmostEqual(calibrate.step(0.72, [0.1] * 40), 0.7)
        self.assertAlmostEqual(calibrate.step(1.0, [1.05] * 40), 1.05)

    def test_waits_for_samples_and_28_days(self):
        state = {"multipliers": {"index:5": 1.0}, "checked": "2026-12-01", "history": []}
        thin, ok = {"status": "thin", "n": 9, "windows": 2}, {"status": "ok", "n": 40, "windows": 6}
        needs = {"index:5": [2.0] * 40}
        self.assertEqual(calibrate.update(state, {"index:5": thin}, needs, "2027-01-02")["multipliers"]["index:5"], 1.0)
        self.assertEqual(calibrate.update(state, {"index:5": ok}, needs, "2026-12-19")["multipliers"]["index:5"], 1.0)
        new = calibrate.update(state, {"index:5": ok}, needs, "2027-01-02")
        self.assertAlmostEqual(new["multipliers"]["index:5"], 1.1)
        self.assertEqual(new["history"][0]["n"], 40)


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def go(self, now, data):
        return main.run(at(now), root=self.root, fetch=fetcher(data), cfg=CFG)

    def records(self):
        return sorted(p.name for p in (self.root / "research/forecast/records").glob("*.json"))

    def full(self, **drop):
        return {"^KS11": series("2027-01-29", seed=1, drop=drop.get("kr", ())),
                "^GSPC": series("2027-01-29", seed=2, drop=drop.get("us", ())),
                "AAA": series("2027-01-29", seed=3, drop=drop.get("us", ()))}

    def test_each_market_is_recorded_once_a_day(self):
        data = self.full()
        self.go("2026-12-21T10:47", data)
        self.assertEqual(self.records(), ["2026-12-18_us.json", "2026-12-21_kr.json"])
        self.go("2026-12-22T05:17", data)
        self.go("2026-12-22T10:47", data)
        self.go("2026-12-22T14:17", data)
        self.assertEqual(self.records(), ["2026-12-18_us.json", "2026-12-21_kr.json", "2026-12-21_us.json", "2026-12-22_kr.json"])

    def test_scores_daily_without_touching_original(self):
        data = self.full()
        for day in (22, 23, 24, 25, 26):
            self.go(f"2026-12-{day}T05:17", data)
        path = self.root / "research/forecast/records/2026-12-21_us.json"
        before = path.read_bytes()
        self.assertEqual(self.go("2026-12-26T10:47", data)["live"]["index:5"]["n"], 0)
        view = self.go("2026-12-29T05:17", data)                       # 12/21 + 5거래일 = 12/28
        self.assertEqual((view["live"]["index:5"]["n"], view["live"]["stock:5"]["n"]), (1, 1))
        view = self.go("2026-12-30T05:17", data)
        self.assertEqual((view["live"]["index:5"]["n"], view["live"]["index:5"]["windows"]), (2, 1))   # 겹치면 독립 1개
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual([p.name for p in (self.root / "research/forecast/outcomes").glob("*.json")], ["2026-12.json"])

    def test_holiday_is_not_a_miss_but_a_lost_day_is(self):
        data = self.full(us=("2026-12-25",))
        for now in ("2026-12-24T05:17", "2026-12-25T05:17", "2026-12-26T05:17"):
            view = self.go(now, data)
        self.assertEqual([r for r in self.records() if "us" in r], ["2026-12-23_us.json", "2026-12-24_us.json"])
        self.assertEqual(view["missed"], [])
        view = self.go("2026-12-30T05:17", data)                       # 12/28 종가는 기록하지 못했다
        self.assertEqual([m for m in view["missed"] if m["market"] == "us"], [{"market": "us", "basis": "2026-12-28"}])

    def test_one_failed_symbol_does_not_block_others(self):
        data = self.full()
        del data["AAA"]
        view = self.go("2026-12-22T05:17", data)
        self.assertEqual({i["symbol"] for i in view["items"]}, {"^GSPC"})
        self.assertEqual(view["skipped"][0]["symbol"], "AAA")

    def test_total_fetch_failure_keeps_going(self):
        self.assertEqual(self.go("2026-12-22T05:17", {})["items"], [])


if __name__ == "__main__":
    unittest.main()
