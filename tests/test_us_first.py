import unittest

import numpy as np
import pandas as pd

from theme_lab import us_first as F
from theme_lab.data import load_map_all


class UsFirstTests(unittest.TestCase):
    def test_links_exist_in_map(self):
        tm = load_map_all()
        us, kr = (set(tm[tm.market == m].theme) for m in ("us", "kr"))
        self.assertLessEqual(set(F.LINKS), us)
        self.assertLessEqual({k for v in F.LINKS.values() for k in v}, kr)

    def test_money_labels(self):
        self.assertEqual(F.money(4.2, 1.0, 10, 10), "거래만 쏠림, 큰손 비중 작음")
        self.assertEqual(F.money(1.9, 5.9, 10, 50), "큰손까지 유입")
        self.assertIn("기관이 주도", F.money(1.5, 4.2, -30, 90))
        self.assertIn("외국인이 주도", F.money(1.1, 3.0, 90, -30))
        self.assertEqual(F.money(2.5, -3.3, -10, 2), "거래만 늘고 큰손은 매도")
        self.assertEqual(F.money(1.0, -3.0), "큰손 이탈")
        self.assertEqual(F.money(None, 1.0), "자료 부족")

    def test_no_theme_is_left_out(self):
        tm = load_map_all()
        us = {"ret": pd.DataFrame(0., index=pd.bdate_range("2026-08-01", periods=85), columns=tm[tm.market == "us"].code)}
        kr = {"ret": pd.DataFrame(0., index=us["ret"].index, columns=tm[tm.market == "kr"].code)}
        x = F.build(us | {"tv": us["ret"] + 1}, kr | {"tv": kr["ret"] + 1}, tm)
        self.assertNotIn("개별 재료", x["kr"])
        self.assertIn("메모리", x["kr"])

    def test_relation(self):
        self.assertEqual(F.relation(12, 86), "미국과 함께 강함")
        self.assertEqual(F.relation(1, 20), "한국만 강함")
        self.assertEqual(F.relation(14, -4), "미국만 강함")
        self.assertEqual(F.relation(-28, -19), "둘 다 약함")

    def test_link_uses_only_earlier_us_day_once(self):
        d = pd.bdate_range("2026-09-01", periods=60)
        rng = np.random.default_rng(0)
        us = pd.DataFrame(rng.normal(0, .01, (60, 4)), index=d, columns=list("abcd"))
        kr = pd.DataFrame(0., index=d, columns=list("wxyz"))
        kr[["w", "x"]] = np.repeat((us[["a", "b"]].mean(axis=1) - us.mean(axis=1)).shift(1).to_numpy()[:, None], 2, 1)
        r, n = F.link(us, kr.fillna(0), ["a", "b"], ["w", "x"])
        self.assertGreater(r, .99)                              # 전날 미국과 정확히 맞물린다
        self.assertEqual(n, 59)
        r2, _ = F.link(us, kr.shift(-1).fillna(0), ["a", "b"], ["w", "x"])
        self.assertLess(abs(r2), .4)                            # 같은 날(미래) 정보는 쓰지 않는다
        self.assertEqual(F.link(us.drop(d[10:20]), kr.fillna(0), ["a", "b"], ["w", "x"])[1], 49)

    def test_themes_share_and_flow(self):
        d = pd.bdate_range("2026-08-01", periods=85)
        cs = [f"{i:06d}" for i in range(8)]
        ret = pd.DataFrame(0., index=d, columns=cs)
        ret.loc[d[-60]:, cs[:4]] = .001
        tv = pd.DataFrame(100., index=d, columns=cs)
        tv.loc[d[-20]:, cs[:4]] = 300.
        p = {"ret": ret, "tv": tv, "frgn": tv * .05, "inst": tv * .01}
        x = F.themes(p, {"가": cs[:4], "나": cs[4:], "작음": cs[:2]})
        self.assertEqual(set(x), {"가", "나"})
        self.assertAlmostEqual(x["가"]["x"], 1.5)
        self.assertAlmostEqual(x["가"]["net"], 6.0)
        self.assertGreater(x["가"]["r60"], 0)
        self.assertEqual(x["가"]["money"], "큰손까지 유입")


if __name__ == "__main__":
    unittest.main()
