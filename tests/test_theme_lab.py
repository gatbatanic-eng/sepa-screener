import unittest

import numpy as np
import pandas as pd

from theme_lab.data import load_map, yahoo_symbol
from theme_lab.review import theme_corr, weekly_excess


class ReviewTests(unittest.TestCase):
    def test_map_is_complete_and_unique(self):
        tm = load_map()
        self.assertGreater(len(tm), 1000)
        self.assertEqual(yahoo_symbol("kr", "005930", "KOSPI"), "005930.KS")
        self.assertEqual(yahoo_symbol("us", "BRK.B", "US"), "BRK-B")

    def test_own_theme_wins_for_co_moving_stocks(self):
        rng = np.random.default_rng(0)
        fa, fb = rng.normal(0, .02, 500), rng.normal(0, .02, 500)
        ret = pd.DataFrame({f"{g}{i}": f + rng.normal(0, .01, 500) for g, f in (("a", fa), ("b", fb)) for i in range(5)})
        th = pd.Series({c: c[0] for c in ret})
        th["a4"] = "b"  # 잘못 분류한 종목
        c, _ = theme_corr(weekly_excess(ret), th)
        self.assertEqual(c.loc["a0"].idxmax(), "a")
        self.assertEqual(c.loc["a4"].idxmax(), "a")


class StageTests(unittest.TestCase):
    @staticmethod
    def panel(seed=1, days=900, themes=12, per=6):
        rng = np.random.default_rng(seed)
        idx = pd.bdate_range("2020-01-01", periods=days)
        lab, cols = {}, {}
        for t in range(themes):
            f = rng.normal(0, .01, days)
            if t == 0:
                f[600:660] += .012       # 600일째부터 60일간 새로 강해지는 테마
            for i in range(per):
                c = f"T{t:02d}_{i}"
                lab[c] = f"T{t:02d}"
                cols[c] = f + rng.normal(0, .012, days)
        r = pd.DataFrame(cols, index=idx)
        close = 1000 * (1 + r).cumprod()
        tv = pd.DataFrame(1e10, index=idx, columns=close.columns)
        tv.iloc[600:660, :per] *= 3
        return close, tv, 100 * (1 + r.mean(axis=1)).cumprod(), pd.Series(lab)

    def test_emerging_theme_is_detected(self):
        from theme_lab.stages import prepare, theme_stages
        close, tv, idx, lab = self.panel()
        st = theme_stages(prepare(close, tv, idx, "kr"), lab)
        first = lambda s: int(np.flatnonzero(st[s]["T00"].to_numpy()[600:])[0])
        self.assertLess(first("SPROUT"), 30)
        self.assertLess(first("LEAD"), 60)
        self.assertTrue(st["SPREAD"]["T00"].iloc[600:660].any())

    def test_stages_do_not_use_the_future(self):
        from theme_lab.stages import pick_masks, prepare, theme_stages
        close, tv, idx, lab = self.panel()
        cut = 640
        c2, t2 = close.copy(), tv.copy()
        c2.iloc[cut + 1:] *= np.linspace(1, 1.5, len(close) - cut - 1)[:, None] * np.random.default_rng(9).uniform(.95, 1.05, c2.iloc[cut + 1:].shape)
        t2.iloc[cut + 1:] *= 7
        a, b = prepare(close, tv, idx, "kr"), prepare(c2, t2, idx, "kr")
        sa, sb = theme_stages(a, lab), theme_stages(b, lab)
        for k in sa:
            pd.testing.assert_frame_equal(sa[k].iloc[:cut + 1], sb[k].iloc[:cut + 1])
        ma, mb = pick_masks(a, lab, sa), pick_masks(b, lab, sb)
        for k in ma:
            np.testing.assert_array_equal(ma[k][:cut + 1], mb[k][:cut + 1])

    def test_forward_return_enters_next_close(self):
        from theme_lab.stages import prepare
        close, tv, idx, _ = self.panel()
        d = prepare(close, tv, idx, "kr")
        c = close.columns[3]
        self.assertAlmostEqual(d["fwd"][5][c].iloc[700], close[c].iloc[706] / close[c].iloc[701] - 1, places=9)
        self.assertTrue(np.isnan(d["fwd"][5][c].iloc[-6]))
        self.assertFalse(np.isnan(d["fwd"][5][c].iloc[-7]))

    def test_tranche_curve_matches_hand_calculation(self):
        from theme_lab.stages import TRANCHE, tranche_curve
        r = np.full((40, 2), .01)
        m = np.zeros((40, 2), bool)
        m[0] = True
        x = tranche_curve(r, m, .005)
        self.assertEqual(np.count_nonzero(x), TRANCHE)
        self.assertAlmostEqual(x.sum(), ((1.01 ** TRANCHE - 1) - .005) / TRANCHE)
        self.assertEqual(x[0], 0)
        self.assertEqual(x[1], 0)


class SupplementTests(unittest.TestCase):
    def test_upswings(self):
        from theme_lab.supplement import upswings
        e = np.array([1, .9, 1.0, 1.2, 1.3, 1.1, 1.05, 1.4, 1.5, 1.49])
        self.assertEqual(upswings(e, .25, .12), [(1, 4), (6, 8)])


class DailyTests(unittest.TestCase):
    def test_score_call_excludes_entry_gap(self):
        from theme_lab.daily import score_call
        ix = pd.bdate_range("2026-01-05", periods=8)
        ret = pd.DataFrame({"A": [0, .10] + [.01] * 6, "B": [0, 0.0] + [.0] * 6}, index=ix)
        s = score_call(ret, ["A"], str(ix[0].date()))
        self.assertEqual(s["day1"], 5.0)                                   # 첫날 갭 포함 하루
        self.assertAlmostEqual(s["after5"], round((1.01 ** 5 - 1) / 2 * 100, 2), places=2)
        self.assertIsNone(score_call(ret.iloc[:6], ["A"], str(ix[0].date()))["after5"])      # 5거래일이 안 찼으면 비워 둔다

    def test_scoreboard_direction_and_pilot(self):
        from theme_lab.daily import scoreboard
        ix = pd.bdate_range("2026-01-05", periods=8)
        ret = pd.DataFrame({"A": [0] + [-.02] * 7, "B": [0.0] * 8}, index=ix)
        tm = pd.DataFrame({"market": ["kr", "kr"], "theme": ["가", "나"], "code": ["A", "B"]})
        b = {"date": "2026-01-06", "base": {"kr": str(ix[0].date())}, "calls": [{"market": "kr", "theme": "가", "dir": "down"}], "stageOnly": {"kr": ["나"]}}
        s = scoreboard({"kr": ret}, tm, [b, {**b, "pilot": True}])
        self.assertEqual((len(s["rows"]), s["summary"]["call"]["after5"]["n"], s["summary"]["call"]["after5"]["hitPct"]), (4, 1, 100))
        with self.assertRaises(ValueError):
            scoreboard({"kr": ret}, tm, [{**b, "calls": [{"market": "kr", "theme": "없음"}]}])

    def test_extra_map_uses_known_themes(self):
        from theme_lab.data import load_map, load_map_all
        a, b = load_map(), load_map_all()
        self.assertGreater(len(b), len(a))
        k = a[a["market"] == "kr"].drop_duplicates("theme").set_index("theme")["group"]
        x = b.iloc[len(a):]
        self.assertTrue((x["market"] == "kr").all())
        self.assertEqual(list(x["theme"].map(k)), list(x["group"]))
