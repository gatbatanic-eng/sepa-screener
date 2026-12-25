import copy
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from theme_lab import board as B


def row(**k):
    return {"r60": 0., "r20": 5., "r5": 5., "d1": 0., "prev20": 0., "x5": 1., "net20": 3., "net5": 3., "won5": 100., "solo": 30., "big": "가나", "codes": ["a"],
            "stocks": [{"code": "a", "name": "<가&나>", "r5": 1., "d1": 1., "won5": 10.}]} | k


REC = {"date": "2026-12-28", "written": "07:30", "pilot": False, "base": {"kr": "2026-12-24", "us": "2026-12-24"},
       "picks": [{"theme": "방산"} | row()], "hot": [{"theme": "보안"} | row(r60=80., state="계속")], "us": [{"theme": "방산", "d1": 1., "kr": ["방산"]}]}
NOTE = {"headline": "제목", "us": {"line": "미국"}, "picks": {"방산": {"conf": "낮음", "why": "이유", "weak": "약점"}}, "hot": {"보안": "한 줄"}, "checks": [{"what": "방산", "right": "r", "wrong": "w"}]}


class BoardTests(unittest.TestCase):
    def test_pick_rule_edges(self):
        t = {"통과": row(), "이미뜸": row(r60=10.1), "최근약함": row(r5=2.9), "20일약함": row(r20=2.9), "돈없음": row(net20=1.9, x5=1.2), "거래로통과": row(net20=0., x5=1.3, net5=9.)}
        self.assertEqual(B.pick(t), ["거래로통과", "통과"])
        self.assertEqual(len(B.pick({str(i): row() for i in range(9)})), 3)
        self.assertEqual(B.pick({"없음": row(r60=50.)}), [])
        self.assertEqual(B.hot(t), ["이미뜸"])
        h = {str(i): row(r60=90. - i, won5=1.) for i in range(4)} | {"작음": row(r60=20., won5=5.), "큰돈": row(r60=11., won5=-900.)}
        self.assertEqual(B.hot(h), ["0", "1", "2", "3", "큰돈"])

    def test_state(self):
        self.assertEqual(B.state(row(net5=11.9)), "계속")
        self.assertEqual(B.state(row(net5=-2.)), "식는 중")
        self.assertEqual(B.state(row(net5=.1, r20=41., prev20=48.)), "힘 빠짐")
        self.assertEqual(B.state(row(net5=.2, x5=4.3)), "거래만 과열")
        self.assertEqual(B.state(row(net5=.2)), "지켜보기")

    def test_table_uses_flow_share(self):
        d, cs = pd.bdate_range("2026-08-03", periods=90), list("abcdefgh")
        ret, tv = pd.DataFrame(0., index=d, columns=cs), pd.DataFrame(100., index=d, columns=cs)
        ret.loc[d[-1], cs[:4]] = .08
        x = B.table({"ret": ret, "tv": tv, "frgn": tv * .05, "inst": tv * .01}, {"가": cs[:4], "나": cs[4:], "작음": cs[:3]}, {})
        self.assertEqual(set(x), {"가", "나"})
        self.assertAlmostEqual(x["가"]["r5"], 4.0)
        self.assertAlmostEqual(x["가"]["prev20"], 0.0)
        self.assertAlmostEqual(x["가"]["net5"], 6.0)
        self.assertAlmostEqual(x["가"]["won5"], 120.0)

    def test_score_starts_after_record_close_and_counts_once(self):
        d = pd.bdate_range("2026-12-21", periods=40)
        ret = pd.DataFrame(0., index=d, columns=["a", "b"])
        ret.loc["2026-12-28", "a"] = .30                         # 기록한 날의 상승은 성적에 넣지 않는다
        ret.loc["2026-12-29", "a"] = .10
        again = copy.deepcopy(REC) | {"date": "2026-12-30"}
        late = copy.deepcopy(REC) | {"date": "2026-12-22", "pilot": True}
        s = [x for x in B.scores([REC, again, late], ret) if x["kind"] == "picks"]
        self.assertEqual([(x["date"], x["d5"], x["d20"]) for x in s], [("2026-12-28", 5.0, 5.0)])
        self.assertIsNone(B.scores([REC], ret[:8])[0]["d5"])
        self.assertEqual(B.tally(s, "picks", "d5"), {"n": 1, "win": 1, "avg": 5.0})

    def test_page_escapes_and_needs_every_note(self):
        h = B.page(REC, NOTE | {"headline": "<script>x"}, [])
        self.assertIn("&lt;script&gt;x", h)
        self.assertIn("&lt;가&amp;나&gt;", h)
        self.assertNotIn("<!--BODY-->", h)
        for bad in (NOTE | {"picks": {}}, NOTE | {"hot": {}}, NOTE | {"picks": NOTE["picks"] | {"원전": {}}}, NOTE | {"sources": [{"title": "x", "url": "javascript:1"}]}):
            with self.assertRaises(ValueError):
                B.page(REC, bad, [])

    def test_no_pick_day(self):
        self.assertIn("조건을 채운 새 테마가 없다", B.page(REC | {"picks": []}, NOTE | {"picks": {}}, []))

    def test_record_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "2026-12-28.json"
            p.write_text(json.dumps(REC), encoding="utf-8")
            B.main([], Path(t), datetime(2026, 12, 28, 8, 0))
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), REC)


if __name__ == "__main__":
    unittest.main()
