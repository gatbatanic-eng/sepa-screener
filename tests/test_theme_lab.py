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
