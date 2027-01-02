"""주도주 지도에 붙일 국내 시장 전체 숫자를 한국투자증권에서 받는다.

시세 조회 전용. 계좌·주문 기능은 부르지 않는다. 키와 토큰은 출력하거나 저장하지 않는다.
주도주 순위와 실전 기록에는 쓰지 않는다(화면 참고용). 결과: docs/leaders/market_kr.json
(python -m scripts.kis_market)
"""
import datetime as dt
import http.client
import json
import os
import re
import sys
import time
from urllib.parse import urlencode

KST = dt.timezone(dt.timedelta(hours=9))
HOST = "openapi.koreainvestment.com"
BASE = "/uapi/domestic-stock/v1/quotations/"
ALLOWED = {"inquire-index-daily-price", "inquire-index-category-price", "inquire-investor-daily-by-market",
           "volume-rank", "mktfunds"}


class Client:
    def __init__(self):
        self.key, self.secret = (os.environ.pop(k, "").strip() for k in ("KIS_APP_KEY", "KIS_APP_SECRET"))
        if not self.key or not self.secret:
            sys.exit("KIS 키 없음")
        self.conn = http.client.HTTPSConnection(HOST, 9443, timeout=15)
        body = json.dumps(dict(grant_type="client_credentials", appkey=self.key, appsecret=self.secret))
        self.token = self._send("POST", "/oauth2/tokenP", body, {"Content-Type": "application/json"}).get("access_token")
        if not self.token:
            sys.exit("KIS 토큰 없음")

    def _send(self, method, path, body, headers, tries=3):
        for n in range(tries):
            try:
                self.conn.request(method, path, body, headers)
                res = self.conn.getresponse()
                data = json.loads(res.read())
            except (http.client.HTTPException, OSError, ValueError) as e:
                self.conn.close()
                code = type(e).__name__
            else:
                if res.status == 200 and data.get("rt_cd", "0") == "0":
                    return data
                code = str(data.get("msg_cd") or data.get("error_code") or "")
                code = code if re.fullmatch("[A-Z]{2,6}[0-9]{3,6}", code) else f"http{res.status}"
            print("KIS 재시도", n + 1, code, flush=True)
            if n + 1 < tries:
                time.sleep(65 if method == "POST" else 3)
        raise RuntimeError("KIS " + code)

    def get(self, name, tr, **params):
        if name not in ALLOWED:
            raise RuntimeError("허용하지 않은 기능")
        time.sleep(1.2)
        return self._send("GET", BASE + name + "?" + urlencode(params), None, {
            "authorization": "Bearer " + self.token, "appkey": self.key, "appsecret": self.secret,
            "custtype": "P", "tr_id": tr, "Content-Type": "application/json; charset=utf-8"})


def calls(c, day):
    """(이름, 응답) 을 차례로 준다. 하나가 실패해도 나머지는 받는다."""
    plan = []
    for m, code, cls, mk in (("KOSPI", "0001", "K", "KSP"), ("KOSDAQ", "1001", "Q", "KSQ")):
        plan += [
            (m + ".index", "inquire-index-daily-price", "FHPUP02120000", dict(
                FID_PERIOD_DIV_CODE="D", FID_COND_MRKT_DIV_CODE="U", FID_INPUT_ISCD=code, FID_INPUT_DATE_1=day)),
            (m + ".investor", "inquire-investor-daily-by-market", "FHPTJ04040000", dict(
                FID_COND_MRKT_DIV_CODE="U", FID_INPUT_ISCD=code, FID_INPUT_DATE_1=day, FID_INPUT_ISCD_1=mk,
                FID_INPUT_DATE_2=day, FID_INPUT_ISCD_2=code)),
            (m + ".sector", "inquire-index-category-price", "FHPUP02140000", dict(
                FID_COND_MRKT_DIV_CODE="U", FID_INPUT_ISCD=code, FID_COND_SCR_DIV_CODE="20214",
                FID_MRKT_CLS_CODE=cls, FID_BLNG_CLS_CODE="0"))]
    plan += [
        ("rank", "volume-rank", "FHPST01710000", dict(
            FID_COND_MRKT_DIV_CODE="J", FID_COND_SCR_DIV_CODE="20171", FID_INPUT_ISCD="0000", FID_DIV_CLS_CODE="1",
            FID_BLNG_CLS_CODE="3", FID_TRGT_CLS_CODE="111111111", FID_TRGT_EXLS_CLS_CODE="0000000000",
            FID_INPUT_PRICE_1="", FID_INPUT_PRICE_2="", FID_VOL_CNT="", FID_INPUT_DATE_1="")),
        ("funds", "mktfunds", "FHKST649100C0", dict(FID_INPUT_DATE_1=day))]
    for name, ep, tr, params in plan:
        try:
            yield name, c.get(ep, tr, **params)
        except RuntimeError as e:
            print(name, e, flush=True)


def probe():
    for name, b in calls(Client(), dt.datetime.now(KST).strftime("%Y%m%d")):
        for k in ("output", "output1", "output2"):
            v = b.get(k)
            if v:
                rows = v if isinstance(v, list) else [v]
                print("##", name, k, len(rows))
                for r in rows[:40 if name.endswith("sector") and k == "output2" else 3]:
                    print("  ", json.dumps(r, ensure_ascii=False)[:1500])


if __name__ == "__main__":
    probe()
