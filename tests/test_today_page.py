"""오늘 시장과 종목 화면: 종목 구분, 시장 판정, 화면이 쓰는 값이 자료에 있는지."""
import json
import unittest
from pathlib import Path

import pandas as pd

from theme_lab.today import label_of, regime, regimes

ROOT = Path(__file__).resolve().parents[1]


class TodayPage(unittest.TestCase):
    def row(self, state="HOLD", close=100.0, sma50=95.0):
        return {"exitState": state, "close": close, "sma50": sma50}

    def test_label(self):
        self.assertEqual(label_of(self.row()), "관심")
        self.assertEqual(label_of(self.row(close=130, sma50=100)), "과열")
        self.assertEqual(label_of(self.row("PROFIT_ALERT")), "과열")
        self.assertEqual(label_of(self.row("WATCH_EXIT", 130, 100)), "조심")

    def test_regime_uses_kospi(self):
        f = pd.DataFrame({"market": ["KOSPI", "KOSDAQ", "KOSDAQ"], "regime": ["GREEN", "RED", "RED"]})
        self.assertTrue(regime(f, "kr"))
        self.assertIsNone(regime(f.assign(regime=None), "kr"))

    def test_regimes_per_market(self):
        f = pd.DataFrame({"market": ["KOSPI", "KOSDAQ", "KOSDAQ"], "regime": [None, "RED", "RED"], "sizeFactor": [None, 0.2, 0.2]})
        self.assertEqual(regimes(f), {"KOSDAQ": {"regime": "RED", "size": 0.2}})
        self.assertEqual(regimes(f.drop(columns="sizeFactor")), {"KOSDAQ": {"regime": "RED", "size": None}})

    def test_data_file(self):
        j = json.loads((ROOT / "docs/today/data.json").read_text(encoding="utf-8"))
        for m in ("kr", "us"):
            v = j["markets"][m]
            self.assertTrue(v["themes"])
            for s in v["stocks"]:
                self.assertIn(s["label"], ("관심", "과열", "조심"))
                if s["range"]:
                    q = [s["range"][k] for k in ("10", "25", "50", "75", "90")]
                    self.assertEqual(q, sorted(q))


if __name__ == "__main__":
    unittest.main()
