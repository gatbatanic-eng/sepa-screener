"""주도주 지도에 붙일 국내 시장 전체 숫자를 한국투자증권에서 받는다.

시세 조회 전용. 계좌·주문 기능은 부르지 않는다. 키와 토큰은 출력하거나 저장하지 않는다.
주도주 순위와 실전 기록에는 쓰지 않는다(화면 참고용). 결과: docs/leaders/market_kr.json
(python -m scripts.kis_market)
"""
import datetime as dt
import http.client
import json
import os
import pathlib
import re
import sys
import time
from urllib.parse import urlencode

KST = dt.timezone(dt.timedelta(hours=9))
HOST = "openapi.koreainvestment.com"
BASE = "/uapi/domestic-stock/v1/quotations/"
OUT = pathlib.Path("docs/leaders/market_kr.json")
DROP = {"0024", "0025", "0027"}  # 금융·업종 전체와 겹치는 묶음(증권·보험·제조)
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
            FID_BLNG_CLS_CODE="3", FID_TRGT_CLS_CODE="111111111", FID_TRGT_EXLS_CLS_CODE="0000001101",
            FID_INPUT_PRICE_1="", FID_INPUT_PRICE_2="", FID_VOL_CNT="", FID_INPUT_DATE_1="")),
        ("funds", "mktfunds", "FHKST649100C0", dict(FID_INPUT_DATE_1=day))]
    for name, ep, tr, params in plan:
        try:
            yield name, c.get(ep, tr, **params)
        except RuntimeError as e:
            print(name, e, flush=True)


def ymd(x):
    x = str(x)
    if not re.fullmatch(r"\d{8}", x):
        raise ValueError("날짜 형식")
    return f"{x[:4]}-{x[4:6]}-{x[6:]}"


def build(got, old, now):
    """응답 묶음을 화면용 숫자로 줄인다. 금액은 억원. 장중 값이면 ValueError."""
    day = ymd(got["KOSPI.index"]["output2"][0]["stck_bsop_date"])
    today = now.strftime("%Y-%m-%d")
    if day > today or (now.weekday() < 5 and dt.time(8, 30) <= now.time() < dt.time(15, 35)) \
            or (day == today and now.time() < dt.time(15, 35)):
        raise ValueError("장중이거나 날짜가 맞지 않음")
    out = dict(version=1, date=day, at=now.isoformat(timespec="minutes"), markets={})
    for m in ("KOSPI", "KOSDAQ"):
        if m + ".index" not in got:
            continue
        h, rows = got[m + ".index"]["output1"], got[m + ".index"]["output2"]
        if ymd(rows[0]["stck_bsop_date"]) != day:
            continue
        r = dict(close=float(h["bstp_nmix_prpr"]), chg=float(h["bstp_nmix_prdy_ctrt"]), up=int(h["ascn_issu_cnt"]),
                 flat=int(h["stnr_issu_cnt"]), down=int(h["down_issu_cnt"]), turnover=round(int(h["acml_tr_pbmn"]) / 100))
        past = [int(x["acml_tr_pbmn"]) for x in rows[1:21]]
        if len(past) == 20 and sum(past):
            r["turnoverVs20"] = round(int(h["acml_tr_pbmn"]) * 20 / sum(past), 2)
        inv = got.get(m + ".investor", {}).get("output") or []
        if len(inv) >= 5 and ymd(inv[0]["stck_bsop_date"]) == day:
            r["net"] = {k: [round(int(inv[0][f]) / 100), round(sum(int(x[f]) for x in inv[:5]) / 100)] for k, f in (
                ("외국인", "frgn_ntby_tr_pbmn"), ("기관", "orgn_ntby_tr_pbmn"), ("개인", "prsn_ntby_tr_pbmn"))}
        out["markets"][m] = r
    hist = {k: v for k, v in old.get("sectorHistory", {}).items() if k < day}
    sec = [x for x in got.get("KOSPI.sector", {}).get("output2") or []
           if "0005" <= x["bstp_cls_code"] <= "0030" and x["bstp_cls_code"] not in DROP]
    total = int(got["KOSPI.index"]["output1"]["acml_tr_pbmn"])
    if sec and total:
        share = {x["hts_kor_isnm"]: round(int(x["acml_tr_pbmn"]) / total, 4) for x in sec}
        past = list(hist.values())[-20:]
        out["sectors"] = sorted(([x["hts_kor_isnm"], share[x["hts_kor_isnm"]], float(x["bstp_nmix_prdy_ctrt"]),
                                  round(share[x["hts_kor_isnm"]] - sum(p.get(x["hts_kor_isnm"], 0) for p in past) / len(past), 4)
                                  if len(past) >= 5 else None] for x in sec), key=lambda r: -r[1])
        hist[day] = share
    out["sectorHistory"] = {k: hist[k] for k in sorted(hist)[-20:]}
    top = [x for x in got.get("rank", {}).get("output") or [] if int(x["acml_tr_pbmn"]) > 0]
    if top:
        # 등락률(prdy_ctrt)은 시간외 거래가 섞여 거래소 종가와 달라서 저장하지 않는다
        out["top"] = [[x["mksc_shrn_iscd"], x["hts_kor_isnm"], round(int(x["acml_tr_pbmn"]) / 1e8)]
                      for x in sorted(top, key=lambda x: -int(x["acml_tr_pbmn"]))[:15]]
    f = [x for x in got.get("funds", {}).get("output") or [] if int(x["crdt_loan_rmnd"]) > 0 and int(x["cust_dpmn_amt"]) > 0]
    if len(f) >= 21:
        out["funds"] = dict(date=ymd(f[0]["bsop_date"]), **{k: [int(f[0][c]), int(f[0][c]) - int(f[5][c]), int(f[0][c]) - int(f[20][c])]
                            for k, c in (("credit", "crdt_loan_rmnd"), ("deposit", "cust_dpmn_amt"))})
    return out


def main():
    now = dt.datetime.now(KST)
    got = dict(calls(Client(), now.strftime("%Y%m%d")))
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    try:
        out = build(got, old, now)
    except (KeyError, IndexError, TypeError, ValueError) as e:
        sys.exit(f"KIS 자료 확인 실패, 이전 결과 유지: {type(e).__name__} {e}")
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print("저장", out["date"], "빠진 항목", [k for k in ("sectors", "top", "funds") if k not in out] or "없음")


if __name__ == "__main__":
    main()
