import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from theme_lab import us_lead as U

DAYS = pd.bdate_range("2025-01-01", periods=420)


def prices(cols, slope):
    n = np.arange(len(DAYS))
    return pd.DataFrame({c: 100 * (1 + slope[c]) ** n for c in cols}, index=DAYS)


def data():
    usc = [U.SPY] + list(dict.fromkeys(p[2] for p in U.PAIRS))
    us = prices(usc, {c: .002 - .0001 * i for i, c in enumerate(usc)} | {U.SPY: .001})
    kr = prices([U.K200] + U.CODES, {c: .002 - .0001 * i for i, c in enumerate(U.CODES)} | {U.K200: .0005})
    return us, kr


class UsLeadTests(unittest.TestCase):
    def test_pairs(self):
        self.assertEqual(len(set(U.CODES)), 19)
        self.assertTrue(all(u.count(",") <= 19 for u in U.urls()))

    def test_ranking_order_groups_and_tie(self):
        rows = U.ranking(*data())
        self.assertEqual([r["kr"] for r in rows][:2], ["091160", "445290"])
        self.assertEqual([r["group"] for r in rows], ["top"] * 6 + ["mid"] * 7 + ["bottom"] * 6)
        o = [r["kr"] for r in rows]
        self.assertEqual(o.index("143860"), o.index("244580") + 1)   # 같은 XBI면 앞선 짝이 위

    def test_missing_pairs(self):
        us, kr = data()
        self.assertEqual(len(U.ranking(us.drop(columns="SOXX"), kr)), 18)
        with self.assertRaises(ValueError):
            U.ranking(us.drop(columns=["SOXX", "BOTZ", "KBE"]), kr)

    def test_no_intraday_or_stale(self):
        us, _ = data()
        self.assertEqual(U.cut(us, DAYS[-1], 17).index[-1], DAYS[-2])
        us.iloc[-1, 3:] = np.nan
        self.assertEqual(U.cut(us, DAYS[-1] + pd.Timedelta(days=1), 17).index[-1], DAYS[-2])
        with self.assertRaises(ValueError):
            U.fresh(us, DAYS[-1] + pd.Timedelta(days=6), "미국")

    def test_entry_is_first_high_and_not_extended(self):
        kr = pd.DataFrame({"091160": np.r_[np.linspace(90, 100, 100), np.linspace(96, 95, 319), 101.]}, index=DAYS)
        self.assertEqual(len(U.entries(kr, ["091160"])), 1)
        kr.iloc[-1] = 110
        self.assertEqual(U.entries(kr, ["091160"]), [])               # 20일 평균보다 8% 넘게 높음
        kr.iloc[-1], kr.iloc[-10] = 101.5, 101.
        self.assertEqual(U.entries(kr, ["091160"]), [])               # 60일 안에 이미 신고가

    def test_run_saves_once_a_week_and_scores_after_60_days(self):
        us, kr = data()
        with tempfile.TemporaryDirectory() as t:
            root, i = Path(t), 340
            while DAYS[i].weekday():
                i += 1
            at = lambda k, h=7: datetime(DAYS[k].year, DAYS[k].month, DAYS[k].day, h)
            a = U.run(us, kr, {}, at(i), root)
            self.assertTrue(a["new"] and not a["week"]["pilot"])
            self.assertEqual(a["week"]["base"]["us"], str(DAYS[i - 1].date()))
            f = (root / "weeks" / f"{DAYS[i].date()}.json")
            before = f.read_bytes()
            self.assertFalse(U.run(us, kr, {}, at(i + 1), root)["new"])
            self.assertEqual(f.read_bytes(), before)
            self.assertTrue(U.run(us, kr, {}, at(i + 5, 10), root)["week"]["pilot"])
            self.assertEqual(U.run(us, kr, {}, at(i + 60), root)["state"]["scores"], {})   # 60일째 종가는 다음 날부터 보인다
            s = U.run(us, kr, {}, at(i + 61), root)["state"]["scores"]
            self.assertEqual(list(s), [str(DAYS[i].date())])                               # 시범 주는 채점하지 않는다
            v = s[str(DAYS[i].date())]
            self.assertEqual((v["start"], v["end"]), (str(DAYS[i].date()), str(DAYS[i + 60].date())))
            self.assertGreater(v["spread"], 0)

    def test_track_and_independent(self):
        base = pd.DataFrame(100., index=DAYS, columns=U.CODES)
        up, dn = base.copy(), base.copy()
        up.loc[DAYS[50]:, "091160"], dn.loc[DAYS[50]:, "091160"] = 125, 90
        e = {"date": str(DAYS[40].date()), "kr": "091160"}
        self.assertEqual(U.track(e, up)["result"], "hit")
        self.assertEqual(U.track(e, dn)["result"], "stop")
        self.assertEqual(U.track(e, base)["result"], "none")
        self.assertIsNone(U.track(e, base.iloc[:100]))
        s = [{"start": a, "end": b, "spread": x} for a, b, x in (("2027-01-04", "2027-04-01", 1), ("2027-01-11", "2027-04-08", 9), ("2027-04-01", "2027-07-01", 3))]
        self.assertEqual(U.independent(s), [1, 3])

    def test_value_history(self):
        _, kr = data()
        tv = {c: (kr[c].iloc[-1], 500.) for c in U.CODES}
        old = {str(d.date()): {c: 100 for c in U.CODES} for d in DAYS[-60:-1]}
        h = U.add_value(old, tv, kr)
        self.assertEqual(len(h), 60)
        self.assertEqual(U.add_value(old, {c: (v * 1.01, a) for c, (v, a) in tv.items()}, kr), old)   # 다른 날 값이면 적지 않는다
        self.assertEqual(U.add_value(old, {c: (v, 0.) for c, (v, _) in tv.items()}, kr), old)
        self.assertIsNone(U.bursts(old, str(kr.index[-1].date())))
        h = {k: ({c: 500 for c in U.CODES} if i >= 55 else v) for i, (k, v) in enumerate(sorted(h.items()))}
        self.assertEqual(len(U.bursts(h, str(kr.index[-1].date()))), 19)


if __name__ == "__main__":
    unittest.main()
