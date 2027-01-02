"""코스피 마감 지수와 상승·보합·하락 종목 수를 한국투자증권에서 받아 저장한다.

시세 조회 전용. 계좌·주문 기능은 부르지 않는다. 키와 토큰은 출력하거나 저장하지 않는다.
공개 저장소이므로 시장 숫자만 docs/kis/index_close.json에 남긴다.
(python -m scripts.kis_index_close)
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
OUT = pathlib.Path("docs/kis/index_close.json")
KEEP = 130
PATHS = {"/oauth2/tokenP", "/uapi/domestic-stock/v1/quotations/inquire-index-daily-price"}


def parse(body, now):
    """응답에서 최신 거래일 한 줄과 일별 지수를 뽑는다. 마감 전이거나 숫자가 어긋나면 ValueError."""
    head, rows = body["output1"], body["output2"]
    days = {}
    for r in rows:
        d = str(r.get("stck_bsop_date", ""))
        if re.fullmatch(r"\d{8}", d) and float(r["bstp_nmix_prpr"]) > 0:
            days[f"{d[:4]}-{d[4:6]}-{d[6:]}"] = [float(r["bstp_nmix_oprc"]), float(r["bstp_nmix_prpr"])]
    if len(days) < 25:
        raise ValueError("일별 지수 부족")
    last = max(days)
    if last > now.strftime("%Y-%m-%d"):
        raise ValueError("날짜가 미래")
    if last == now.strftime("%Y-%m-%d") and now.time() < dt.time(15, 31):
        raise ValueError("마감 전")
    close = float(head["bstp_nmix_prpr"])
    if abs(close - days[last][1]) > 0.02:
        raise ValueError("현재 지수와 일별 지수가 다름")
    up, flat, down, hi, lo = (int(head[k]) for k in (
        "ascn_issu_cnt", "stnr_issu_cnt", "down_issu_cnt", "uplm_issu_cnt", "lslm_issu_cnt"))
    total = up + flat + down
    if not 700 <= total <= 1300 or min(up, flat, down, hi, lo) < 0:
        raise ValueError(f"종목 수 이상 {total}")
    row = dict(open=days[last][0], close=close, up=up, flat=flat, down=down, limitUp=hi, limitDown=lo,
               at=now.isoformat(timespec="seconds"))
    return last, row, days


def merge(old, last, row, days):
    """날짜별 종목 수는 쌓고, 지수 일별값은 새 값으로 바꾼다."""
    breadth = dict(old.get("breadth", {}))
    breadth[last] = row
    index = {**old.get("index", {}), **days}
    cut = lambda m: {k: m[k] for k in sorted(m)[-KEEP:]}
    return dict(version=1, market="KOSPI", latest=last, breadth=cut(breadth), index=cut(index))


def fetch(now):
    key, secret = (os.environ.pop(k, "").strip() for k in ("KIS_APP_KEY", "KIS_APP_SECRET"))
    if not key or not secret:
        sys.exit("KIS 키 없음")
    conn = http.client.HTTPSConnection(HOST, 9443, timeout=15)

    def send(method, path, body, headers, tries=3):
        if path.split("?")[0] not in PATHS:
            sys.exit("허용하지 않은 주소")
        for n in range(tries):
            try:
                conn.request(method, path, body, headers)
                res = conn.getresponse()
                data = json.loads(res.read())
            except (http.client.HTTPException, OSError, ValueError) as e:
                conn.close()
                code = type(e).__name__
            else:
                if res.status == 200 and data.get("rt_cd", "0") == "0":
                    return data
                code = str(data.get("msg_cd") or data.get("error_code") or "")
                code = code if re.fullmatch("[A-Z]{2,6}[0-9]{3,6}", code) else f"http{res.status}"
            print("KIS 재시도", n + 1, code, flush=True)
            if n + 1 < tries:
                time.sleep(65 if method == "POST" else 3)
        sys.exit("KIS 실패 " + code)

    token = send("POST", "/oauth2/tokenP", json.dumps(dict(
        grant_type="client_credentials", appkey=key, appsecret=secret)),
        {"Content-Type": "application/json"}).get("access_token")
    if not token:
        sys.exit("KIS 토큰 없음")
    time.sleep(1.2)
    q = urlencode(dict(FID_PERIOD_DIV_CODE="D", FID_COND_MRKT_DIV_CODE="U", FID_INPUT_ISCD="0001",
                       FID_INPUT_DATE_1=now.strftime("%Y%m%d")))
    return send("GET", "/uapi/domestic-stock/v1/quotations/inquire-index-daily-price?" + q, None, {
        "authorization": "Bearer " + token, "appkey": key, "appsecret": secret, "custtype": "P",
        "tr_id": "FHPUP02120000", "Content-Type": "application/json; charset=utf-8"})


def main():
    now = dt.datetime.now(KST)
    try:
        last, row, days = parse(fetch(now), now)
    except (KeyError, TypeError, ValueError) as e:
        sys.exit(f"KIS 자료 확인 실패: {type(e).__name__} {e}")
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    OUT.write_text(json.dumps(merge(old, last, row, days), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("코스피", last, row["close"], "상승", row["up"], "보합", row["flat"], "하락", row["down"],
          "상한", row["limitUp"], "하한", row["limitDown"])


if __name__ == "__main__":
    main()
