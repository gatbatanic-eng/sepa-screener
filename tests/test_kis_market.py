import datetime as dt
import unittest

from scripts.kis_market import KST, build


def got(day="20270104", share=("600", "300")):
    d0 = dt.datetime.strptime(day, "%Y%m%d")
    ds = [(d0 - dt.timedelta(days=i)).strftime("%Y%m%d") for i in range(25)]
    idx = dict(output1=dict(bstp_nmix_prpr="5000", bstp_nmix_prdy_ctrt="-3.0", ascn_issu_cnt="80", stnr_issu_cnt="20",
                            down_issu_cnt="800", acml_tr_pbmn="100000"),
               output2=[dict(stck_bsop_date=x, acml_tr_pbmn="50000" if i else "100000") for i, x in enumerate(ds)])
    inv = dict(output=[dict(stck_bsop_date=x, frgn_ntby_tr_pbmn="-1000", orgn_ntby_tr_pbmn="400", prsn_ntby_tr_pbmn="600") for x in ds])
    sec = dict(output2=[dict(bstp_cls_code=c, hts_kor_isnm=n, acml_tr_pbmn=str(int(v) * 100), bstp_nmix_prdy_ctrt="1.5") for c, n, v in (
        ("0001", "종합", "1000"), ("0013", "전기·전자", share[0]), ("0008", "화학", share[1]), ("0027", "제조", "900"))])
    rank = dict(output=[dict(mksc_shrn_iscd=c, hts_kor_isnm=n, acml_tr_pbmn=str(v), prdy_ctrt="1") for c, n, v in (
        ("000660", "나", 2 * 10**10), ("005930", "가", 3 * 10**10))])
    funds = dict(output=[dict(bsop_date=x, crdt_loan_rmnd=str(200000 - i), cust_dpmn_amt="900000") for i, x in enumerate(ds)])
    return {"KOSPI.index": idx, "KOSPI.investor": inv, "KOSPI.sector": sec, "rank": rank, "funds": funds}


class T(unittest.TestCase):
    after = dt.datetime(2027, 1, 4, 18, 45, tzinfo=KST)

    def test_numbers(self):
        o = build(got(), {}, self.after)
        k = o["markets"]["KOSPI"]
        self.assertEqual((o["date"], k["turnover"], k["turnoverVs20"], k["net"]["외국인"]), ("2027-01-04", 1000, 2.0, [-10, -50]))
        self.assertEqual(o["sectors"], [["전기·전자", 0.6, 1.5, None], ["화학", 0.3, 1.5, None]])
        self.assertEqual([x[1] for x in o["top"]], ["가", "나"])
        self.assertEqual(o["funds"]["credit"], [200000, 5, 20])

    def test_share_change_needs_history(self):
        old = {"sectorHistory": {f"2026-12-2{i}": {"전기·전자": 0.5, "화학": 0.3} for i in range(5)}}
        self.assertEqual(build(got(), old, self.after)["sectors"][0][3], 0.1)

    def test_partial_and_intraday(self):
        g = got(); g.pop("rank"); g.pop("funds")
        self.assertNotIn("top", build(g, {}, self.after))
        for t in (self.after.replace(hour=11), self.after.replace(hour=15, minute=10)):
            with self.assertRaises(ValueError):
                build(got(), {}, t)


if __name__ == "__main__":
    unittest.main()
