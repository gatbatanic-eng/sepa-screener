"""한국 일봉의 시가·고가·저가·종가를 정규장(15:30 마감) 기준으로 맞춘다.

2026-09-14 한국거래소 애프터마켓(16~20시)이 열린 뒤 네이버 일봉(FinanceDataReader 기본 소스)은 애프터마켓 마지막 가격을
종가로 준다(고가·저가에도 섞인다). 야후 일봉은 정규장 종가를 유지하므로 그날부터의 값을 야후로 바꾼다. 거래량은 두 소스가 같다.

마지막 거래일이 야후에 아직 없으면 순서대로
  1) 같은 날 마감 뒤에 받은 증권사 종가(docs/market/money_flow/날짜.json)
  2) 애프터마켓이 시작하는 16시 전에 받은 네이버 값
을 쓰고, 둘 다 없으면 그 봉을 버린다(종가 미확정). 기준일이 지난 종목은 기존 수집 점검이 다음 예약에서 다시 받는다.

이 파일은 하위 시스템끼리 코드를 import하지 않는 저장소 관례에 맞춰 같은 내용으로 복사해 둔다
(루트, screener/, technical_signals/, range_vrebound/src/data/). tests/test_kr_regular_close.py가 네 파일이 같은지 검사한다.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

logger = logging.getLogger(__name__)

AFTER_MARKET_START = pd.Timestamp("2026-09-14")
KST = ZoneInfo("Asia/Seoul")
OHLC = ["Open", "High", "Low", "Close"]
_CODE = re.compile(r"^\d[0-9A-Z]{5}$")
_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
_local = threading.local()


def is_kr_stock(code) -> bool:
    return bool(_CODE.match(str(code)))


def _session():
    if not hasattr(_local, "session"):
        import requests
        _local.session = requests.Session()
        _local.session.headers["User-Agent"] = "Mozilla/5.0"
    return _local.session


def parse_chart(payload: dict) -> pd.DataFrame:
    """야후 차트 응답 → 정규장 일봉. 마지막 거래일 봉이 비어 있으면 현재가 정보(meta)로 채운다.
    확정 가격만 있으면 채운다. 고가·저가까지 있어야 채우던 때(2026-12-22·23 새벽)에는 거의 모든 종목의 마지막 날이 버려졌다."""
    row = ((payload.get("chart") or {}).get("result") or [{}])[0] or {}
    quote = ((row.get("indicators") or {}).get("quote") or [{}])[0] or {}
    stamps = row.get("timestamp") or []
    day = lambda s: pd.Timestamp(datetime.fromtimestamp(s, KST).date())
    frame = pd.DataFrame({k: quote.get(k.lower()) or [None] * len(stamps) for k in OHLC}, index=pd.DatetimeIndex([day(s) for s in stamps]), dtype=float)
    frame = frame[~frame.index.duplicated(keep="last")].dropna()
    frame = frame[(frame > 0).all(axis=1)]
    meta = row.get("meta") or {}
    seen, price = meta.get("regularMarketTime"), meta.get("regularMarketPrice")
    if seen and price:
        at, nan = datetime.fromtimestamp(seen, KST), float("nan")
        last, hi, lo = pd.Timestamp(at.date()), meta.get("regularMarketDayHigh") or nan, meta.get("regularMarketDayLow") or nan
        if (at.hour, at.minute) < (9, 0):          # 시각이 다음 거래일 새벽으로 넘어갔으면 가격은 직전 거래일 종가다. 고가·저가는 어느 날 것인지 몰라 쓰지 않는다
            past = [day(s) for s in stamps if day(s) < last]
            last, hi, lo = (max(past) if past else None), nan, nan
        elif (at.hour, at.minute) < (15, 20):      # 장중 가격은 종가가 아니다
            last = None
        if last is not None and last not in frame.index:
            frame.loc[last] = [nan, float(hi), float(lo), float(price)]
    return frame.sort_index()


def _meta_note(payload: dict) -> str:
    """마지막 봉을 버렸을 때 원인을 알 수 있게 남기는 야후 응답 요약."""
    row = payload["chart"]["result"][0]
    meta, quote = row.get("meta") or {}, ((row.get("indicators") or {}).get("quote") or [{}])[0] or {}
    tail = lambda values: (values or [])[-2:]
    return (f"일봉시각={tail(row.get('timestamp'))} 종가={tail(quote.get('close'))} "
            + " ".join(f"{k[13:]}={meta.get(k)}" for k in ("regularMarketTime", "regularMarketPrice", "regularMarketDayHigh", "regularMarketDayLow")))


def fetch_yahoo(code: str, market: str | None = None) -> pd.DataFrame:
    suffixes = {"KOSPI": (".KS",), "KOSDAQ": (".KQ",), "KOSDAQ GLOBAL": (".KQ",)}.get(str(market or ""), (".KS", ".KQ"))
    params = {"period1": int((AFTER_MARKET_START - pd.Timedelta(days=4)).timestamp()), "period2": int(time.time()) + 86400, "interval": "1d"}
    best = pd.DataFrame(columns=OHLC)
    for suffix in suffixes:
        for attempt in range(3):
            try:
                response = _session().get(_URL.format(symbol=f"{code}{suffix}"), params=params, timeout=12)
                if response.status_code == 404:
                    break
                response.raise_for_status()
                payload = response.json()
                frame = parse_chart(payload)
                if len(frame) > len(best):
                    best = frame
                    best.attrs["meta"] = _meta_note(payload)
                break
            except Exception as exc:  # noqa: BLE001 - 종목 하나의 실패가 전체를 멈추지 않게 한다
                logger.info("[%s] 야후 정규장 시세 실패(%d/3): %s", code, attempt + 1, exc)
                time.sleep(1.5 * (attempt + 1))
    return best


@lru_cache(maxsize=32)
def broker_closes(day: str) -> dict:
    """증권사 마감 자료의 종가. 그 거래일 당일 15:35 이후에 만든 파일만 믿는다(다음 날 만든 파일은 장중 가격일 수 있다)."""
    for root in Path(__file__).resolve().parents:
        path = root / "docs" / "market" / "money_flow" / f"{day.replace('-', '')}.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            made = pd.Timestamp(data["generatedAt"]).tz_convert(KST)
            if str(made.date()) != day or (made.hour, made.minute) < (15, 35):
                return {}
            return {r["code"]: float(r["close"]) for r in data.get("stockUniverse") or [] if r.get("close")}
    return {}


def merge_regular(frame: pd.DataFrame, yahoo: pd.DataFrame, code: str, now: datetime | None = None, broker=broker_closes) -> pd.DataFrame:
    now = now or datetime.now(KST)
    out = frame.copy()
    out[OHLC] = out[OHLC].astype(float)
    days = pd.DatetimeIndex(pd.to_datetime(out.index)).tz_localize(None).normalize()
    kept, last_basis = 0, "regular"
    drop = None
    for pos, day in enumerate(days):
        if day < AFTER_MARKET_START:
            continue
        old = out.iloc[pos][OHLC]
        if day in yahoo.index:
            new = yahoo.loc[day, OHLC].copy()
            if pd.isna(new["Open"]):
                new["Open"] = old["Open"]
            elif old["Open"] > 0 and abs(new["Open"] / old["Open"] - 1) > 1e-3:      # 수정주가 배율이 다르면 네이버 배율로 맞춘다
                new = new * (old["Open"] / new["Open"])
            for k in ("High", "Low"):                       # 야후에 없으면 네이버 값(애프터마켓이 섞일 수 있다)
                new[k] = old[k] if pd.isna(new[k]) else new[k]
            new["High"], new["Low"] = max(new), min(new)
            out.iloc[pos, [out.columns.get_loc(c) for c in OHLC]] = new.to_numpy()
            basis = "regular"
        elif broker(str(day.date())).get(str(code)):
            close = broker(str(day.date()))[str(code)]
            out.iloc[pos, out.columns.get_loc("Close")] = close
            out.iloc[pos, out.columns.get_loc("High")] = max(old["High"], close)
            out.iloc[pos, out.columns.get_loc("Low")] = min(old["Low"], close)
            basis = "broker"
        elif pos == len(days) - 1:
            if day == pd.Timestamp(now.date()) and now.hour < 16:
                basis = "before-after-market"
            else:
                drop, basis = pos, "dropped"
        else:
            kept, basis = kept + 1, "after-market"
        last_basis = basis
    if drop is not None:
        out = out.drop(out.index[drop])
    if "Change" in out.columns:                                    # 등락률 열도 바뀐 종가로 다시 계산한다
        fresh = (pd.DatetimeIndex(pd.to_datetime(out.index)).tz_localize(None) >= AFTER_MARKET_START)
        out["Change"] = out["Change"].where(~fresh, out["Close"].pct_change(fill_method=None))
    out.attrs["krCloseBasis"], out.attrs["krAfterMarketBars"] = last_basis, kept
    return out


def regular_close(frame: pd.DataFrame, code: str, market: str | None = None) -> pd.DataFrame:
    """한국 종목 일봉이면 2026-09-14 이후를 정규장 값으로 바꿔 돌려준다. 지수·미국 종목·빈 표는 그대로 둔다."""
    if frame is None or frame.empty or not is_kr_stock(code) or any(c not in frame.columns for c in OHLC):
        return frame
    if pd.Timestamp(frame.index.max()).tz_localize(None) < AFTER_MARKET_START:
        return frame
    yahoo = fetch_yahoo(str(code), market)
    out = merge_regular(frame, yahoo, str(code))
    if out.attrs["krCloseBasis"] == "dropped":
        logger.warning("[%s] 정규장 종가 미확정 — 마지막 봉을 쓰지 않음 (네이버 마지막 %s, 야후 %s)", code, frame.index.max(), yahoo.attrs.get("meta"))
    return out
