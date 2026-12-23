import unittest
from unittest.mock import patch
import pandas as pd
import us_regular as us


class USClosedTest(unittest.TestCase):
    def setUp(self):
        self.base = pd.DataFrame({"Close": [100., 101.]}, index=pd.to_datetime(["20261218", "20261221"]))
        self.rows = [{"localDate": "20261218", "closePrice": 100}, {"localDate": "20261221", "closePrice": 101},
                     dict(localDate="20261222", openPrice=102, highPrice=104, lowPrice=100, closePrice=103, accumulatedTradingVolume=1200),
                     {"localDate": "20261223", "closePrice": 555}]

    def run_fill(self):
        with patch.object(us, "request", return_value=self.rows):
            return us.fill("US500", self.base, pd.Timestamp("20261222"))

    def test_closed_only(self):
        self.assertEqual(self.run_fill().Close.tolist(), [100, 101, 103])
        self.assertEqual(len(self.base), 2)

    def test_mismatch(self):
        self.rows[1]["closePrice"] = 99
        self.assertEqual(len(self.run_fill()), 2)

    def test_invalid(self):
        self.rows[2]["lowPrice"] = 104
        self.assertEqual(len(self.run_fill()), 2)

    def test_keep_existing(self):
        self.base.loc[pd.Timestamp("20261222"), "Close"] = 120
        self.assertEqual(self.run_fill().Close.tolist(), [100, 101, 120])
