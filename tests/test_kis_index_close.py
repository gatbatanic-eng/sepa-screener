import datetime as dt
import unittest

from scripts.kis_index_close import KST, merge, parse


def body(last="20270104", close="5000.10", up=80):
    days = [dt.datetime.strptime(last, "%Y%m%d") - dt.timedelta(days=i) for i in range(30)]
    rows = [dict(stck_bsop_date=d.strftime("%Y%m%d"), bstp_nmix_oprc="5100", bstp_nmix_prpr="5000.10") for d in days]
    return dict(output1=dict(bstp_nmix_prpr=close, ascn_issu_cnt=str(up), stnr_issu_cnt="20", down_issu_cnt="830",
                             uplm_issu_cnt="1", lslm_issu_cnt="2"), output2=rows)


class T(unittest.TestCase):
    after = dt.datetime(2027, 1, 4, 15, 41, tzinfo=KST)

    def test_parse(self):
        last, row, days = parse(body(), self.after)
        self.assertEqual((last, row["up"], row["down"], row["close"], len(days)), ("2027-01-04", 80, 830, 5000.1, 30))

    def test_reject(self):
        for b, now in ((body(), self.after.replace(hour=14)), (body(close="4990"), self.after),
                       (body(last="20270105"), self.after), (body(up=5), self.after.replace(hour=10)),
                       (body(up=9000), self.after)):
            with self.assertRaises(ValueError):
                parse(b, now)

    def test_merge_keeps_past_breadth(self):
        last, row, days = parse(body(), self.after)
        m = merge({"breadth": {"2026-12-30": {"up": 548}}, "index": {}}, last, row, days)
        self.assertEqual((m["breadth"]["2026-12-30"]["up"], m["latest"]), (548, "2027-01-04"))


if __name__ == "__main__":
    unittest.main()
