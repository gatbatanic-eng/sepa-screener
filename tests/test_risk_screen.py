import copy
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

import generate_dashboard as gd
import risk_screen as R

AS_OF = "2026-12-28"
DATES = pd.bdate_range(end=AS_OF, periods=300)


def price(vol=0.01, seed=0, spike=0.0, volume=1e5):
    r = np.random.default_rng(seed).normal(0, vol, len(DATES))
    r[-5:] += spike
    c = 10_000 * np.cumprod(1 + r)
    return pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": volume}, index=DATES)


class RiskScreenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        codes = [f"{i:05d}0" for i in range(1, 2001)]                       # i 번째가 시총 i 위
        self.listing = pd.DataFrame({"Code": codes, "Name": "종목", "Market": "KOSPI", "Marcap": [1e15 / i for i in range(1, 2001)]})
        self.codes = codes[290:500]                                         # 291~500위 → 중소형은 301~500위 200개
        self.frames = {c: price(seed=i, volume=1e5 * (1 + i % 7)) for i, c in enumerate(self.codes)}
        self.hot = codes[399]
        self.frames[self.hot] = price(vol=0.06, seed=7, spike=0.08, volume=5e7)
        self.rows = [{"code": c, "status": "OK", "priceAsOf": AS_OF, "marcap": 1} for c in self.codes]
        base = {c: 1e15 / (i + 1) / 1e8 / float(self.price_ratio(c)) for i, c in enumerate(codes) if c in self.frames}
        base[self.hot] /= 2                                                  # 주식 수가 2배로 늘었다
        self.caps = self.dir / "caps"
        self.caps.mkdir()
        (self.caps / "2025-12.json").write_text(json.dumps({"date": "2025-12-29", "caps": base}), encoding="utf-8")

    def price_ratio(self, c):
        s = self.frames[c]["Close"]
        return s.iloc[-1] / s[s.index <= "2025-12-29"].iloc[-1]

    def doc(self, **kw):
        return R.evaluate(kw.get("rows", self.rows), kw.get("frames", self.frames), self.listing, AS_OF, self.caps)

    def test_only_mid_caps_and_hot_stock_has_all_flags(self):
        m = self.doc()["members"]
        self.assertEqual(sorted(x["capRank"] for x in m.values()), list(range(301, 501)))
        self.assertEqual((m[self.hot]["count"], m[self.hot]["known"]), (5, 5))
        self.assertAlmostEqual(m[self.hot]["values"]["issue"], 100, delta=0.5)

    def test_flag_shares_follow_calibration(self):
        m = self.doc()["members"]
        for k, s in R.TOP_SHARE.items():
            if k != "turn" and k != "issue":                                 # 이 둘은 합성 자료에 동점이 많다
                self.assertAlmostEqual(sum(k in x["flags"] for x in m.values()) / len(m), s, delta=0.01)

    def test_missing_history_is_unknown_not_safe(self):
        self.frames[self.codes[20]] = self.frames[self.codes[20]].tail(100)
        self.rows[30]["status"] = "확인불가"
        m = self.doc()["members"]
        self.assertIsNone(m[self.codes[20]]["count"])
        self.assertIsNone(m[self.codes[30]]["count"])

    def test_without_year_ago_caps_counts_four(self):
        (self.caps / "2025-12.json").unlink()
        d = self.doc()
        self.assertIsNone(d["issueBase"])
        self.assertEqual((d["members"][self.hot]["count"], d["members"][self.hot]["known"]), (4, 4))

    def test_preferred_and_spac_do_not_take_rank(self):
        extra = pd.DataFrame({"Code": ["005935", "999990"], "Name": ["우선주", "가나스팩1호"], "Market": "KOSPI", "Marcap": 1e16})
        _, rank = R.cap_ranks(pd.concat([extra, self.listing]))
        self.assertEqual(rank["000010"], 1)

    def test_export_keeps_rows_and_saves_caps_once_a_month(self):
        payload = {"market": "kr", "rows": self.rows}
        before = copy.deepcopy(payload)
        out = self.dir / "risk.json"
        R.export_risk(payload, self.frames, self.listing, out, self.caps)
        self.assertEqual(payload, before)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["asOf"], AS_OF)
        saved = (self.caps / "2026-12.json").read_bytes()
        self.listing["Marcap"] *= 2
        R.export_risk(payload, self.frames, self.listing, out, self.caps)
        self.assertEqual((self.caps / "2026-12.json").read_bytes(), saved)

    def test_failure_replaces_old_result(self):
        out = self.dir / "risk.json"
        out.write_text('{"status":"ok","members":{"000010":{}}}', encoding="utf-8")
        with self.assertLogs(R.log, "ERROR"):
            R.export_risk({"market": "kr", "rows": self.rows}, self.frames, self.listing.head(10), out, self.caps)
        d = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((d["status"], d["members"]), ("error", {}))

    def test_us_is_ignored(self):
        out = self.dir / "risk.json"
        R.export_risk({"market": "us", "rows": []}, {}, None, out, self.caps)
        self.assertFalse(out.exists())

    def test_dashboard_reads_result_only_for_kr(self):
        old, gd.DATA_DIR = gd.DATA_DIR, self.dir
        self.addCleanup(setattr, gd, "DATA_DIR", old)
        self.assertEqual(gd.load_risk("kr"), {})
        (self.dir / "risk_kr.json").write_text(json.dumps(self.doc()), encoding="utf-8")
        self.assertEqual(gd.load_risk("us"), {})
        self.assertEqual(gd.load_risk("kr")["members"][self.hot]["count"], 5)
        (self.dir / "risk_kr.json").write_text('{"status":"error","members":{}}', encoding="utf-8")
        self.assertEqual(gd.load_risk("kr"), {})


if __name__ == "__main__":
    unittest.main()
