"""중소형주 위험 신호 개수 (한국, 시가총액 301~1000위) — 경고 표시 전용. 선정·판정 규칙에는 쓰지 않는다.

근거(2026-12-30 연구, 1995~2026년 폐지 종목 포함): 아래 다섯 가지 중 3개 이상이 같은 시총 구간의 상위 20% 인 종목은
2016~2026년 다음 달 수익이 구간 평균보다 1.9%p 낮았고(t -4.6), 1년 뒤 30% 이상 하락한 비율이 48% 였다(0개는 22%).
시총 300위 안에서는 2016년 이후 효과가 없었고 상승 추세의 대형주에서는 반대였으므로 표시하지 않는다.

- 신호: 60일 변동성, 최근 21일 중 가장 많이 오른 5일의 평균 상승률, 60일 평균 거래대금/시총, 1년 주식 수 증가, 21일 상승률.
- 연구의 기준은 '301~1000위 중 60일 거래대금 1000위 안(약 420종목)의 상위 20%' 인데 스크리너는 거래대금 상위 종목만 조회한다. 거래가 많은 종목은 원래 이 값들이 커서
  조회한 종목 안의 상위 20% 로 자르면 위험 종목의 1/3 을 놓친다. TOP_SHARE 는 이를 맞춘 보정값이다
  (2016~2026년 재현: 개수 일치 93%, '3개 이상' 정밀도·재현율 96%. 값은 2006년 이후 거의 변하지 않았다).
- 1년 전 주식 수는 research/risk_caps/YYYY-MM.json(그 시점의 전 종목 시총, 억원)으로 구한다. 달마다 첫 실행에서 한 번 저장한다.
"""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "docs" / "data" / "risk_kr.json"
CAPS = ROOT / "research" / "risk_caps"
RANK_LO, RANK_HI = 301, 1000
TOP_SHARE = {"vol60": 0.268, "max5": 0.289, "turn": 0.281, "issue": 0.222, "ret1m": 0.286}
WARN_COUNT = 3
MIN_BARS, MIN_PEERS, MIN_LISTING = 250, 100, 1500
BASE_DAYS = (330, 400)      # 1년 전 시총으로 인정할 달력일 범위
log = logging.getLogger(__name__)


def cap_ranks(listing: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """전 종목 목록 → (시총 원, 시총 순위). 보통주만(코드 끝 0, 스팩·코넥스 제외)."""
    d = listing[listing["Market"].isin(["KOSPI", "KOSDAQ", "KOSDAQ GLOBAL"])].copy()
    d["Code"] = d["Code"].astype(str).str.strip().str.zfill(6)
    d = d[d["Code"].str.endswith("0") & ~d["Name"].astype(str).str.contains("스팩|기업인수목적")]
    cap = pd.to_numeric(d.drop_duplicates("Code").set_index("Code")["Marcap"], errors="coerce")
    cap = cap[cap > 0]
    if len(cap) < MIN_LISTING:
        raise ValueError(f"시가총액 유효 종목 부족: {len(cap)}")
    if cap.max() < 1e9:                                  # 억원 단위로 온 경우
        cap = cap * 1e8
    return cap, cap.rank(ascending=False, method="first").astype(int)


def base_caps(as_of: str, folder: Path = CAPS) -> tuple[str, dict] | None:
    """as_of 의 1년 전에 가장 가까운 시총 보관본 (날짜, {코드: 억원}). 범위 안에 없으면 None."""
    best = None
    for p in sorted(folder.glob("*.json")):
        doc = json.loads(p.read_text(encoding="utf-8"))
        age = (pd.Timestamp(as_of) - pd.Timestamp(doc["date"])).days
        if BASE_DAYS[0] <= age <= BASE_DAYS[1] and (best is None or abs(age - 365) < best[0]):
            best = (abs(age - 365), doc)
    return (best[1]["date"], best[1]["caps"]) if best else None


def save_caps(as_of: str, cap: pd.Series, folder: Path = CAPS) -> bool:
    """그달 첫 실행에서만 전 종목 시총을 남긴다. 이미 있으면 그대로 둔다."""
    path = folder / f"{as_of[:7]}.json"
    if path.exists():
        return False
    folder.mkdir(parents=True, exist_ok=True)
    caps = {k: round(float(v) / 1e8, 1) for k, v in sorted(cap.items())}
    path.write_text(json.dumps({"date": as_of, "unit": "억원", "caps": caps}, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    return True


def signals(frame: pd.DataFrame, cap: float, base: tuple[str, float] | None) -> dict:
    """종목 하나의 신호 원값. 계산할 수 없는 것은 NaN."""
    d = frame.sort_index()
    d = d[~d.index.duplicated(keep="last")].dropna(subset=["Close"])
    if len(d) < MIN_BARS:
        raise ValueError("이력 부족")
    c, r = d["Close"].astype(float), d["Close"].astype(float).pct_change()
    amount = (c * d["Volume"].astype(float)).tail(60)
    out = {"vol60": r.tail(60).std(), "max5": r.tail(21).nlargest(5).mean(), "ret1m": c.iloc[-1] / c.iloc[-22] - 1,
           "turn": amount.mean() / cap if amount.notna().sum() >= 48 else np.nan, "issue": np.nan}
    if base and base[1] > 0:
        old = c[c.index <= pd.Timestamp(base[0])]
        if len(old) and (pd.Timestamp(base[0]) - old.index[-1]).days <= 10:
            out["issue"] = (cap / (base[1] * 1e8)) / (c.iloc[-1] / old.iloc[-1]) - 1
    return {k: float(v) if math.isfinite(v) else np.nan for k, v in out.items()}


def count(values: pd.DataFrame) -> pd.DataFrame:
    """신호별로 상위 TOP_SHARE 에 드는지. NaN 은 해당 없음."""
    pct = values.rank(pct=True)
    return pd.DataFrame({k: pct[k] > 1 - s for k, s in TOP_SHARE.items()}, index=values.index)


def evaluate(rows: list[dict], frames: dict, listing: pd.DataFrame, as_of: str, folder: Path = CAPS) -> dict:
    cap, rank = cap_ranks(listing)
    base = base_caps(as_of, folder)
    vals, members = {}, {}
    for row in rows:
        code = str(row["code"]).zfill(6)
        k = rank.get(code)
        if k is None or not RANK_LO <= k <= RANK_HI:
            continue
        members[code] = {"capRank": int(k), "count": None, "known": 0, "flags": []}
        try:
            if row.get("status") != "OK" or frames.get(code) is None:
                raise ValueError("원본 데이터 확인불가")
            old = base[1].get(code) if base else None
            vals[code] = signals(frames[code], float(cap[code]), (base[0], old) if old else None)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            members[code]["reason"] = str(exc)
    if len(vals) < MIN_PEERS:
        raise ValueError(f"비교할 중소형 종목 부족: {len(vals)}")
    v = pd.DataFrame.from_dict(vals, orient="index")[list(TOP_SHARE)]
    f = count(v)
    for code in v.index:
        have = v.loc[code].notna()
        members[code].update(count=int(f.loc[code].sum()), known=int(have.sum()), flags=[k for k in TOP_SHARE if f.loc[code, k]],
                             values={k: round(float(v.loc[code, k]) * 100, 1) for k in TOP_SHARE if have[k]})
    return {"status": "ok", "asOf": as_of, "rankRange": [RANK_LO, RANK_HI], "warnCount": WARN_COUNT, "peers": len(v),
            "issueBase": base[0] if base else None, "members": members}


def export_risk(payload: dict, frames: dict, listing: pd.DataFrame | None = None, out: Path = OUT, folder: Path = CAPS) -> None:
    """research_tracker.export_inputs 가 한국 실행에서만 호출한다. 실패하면 어제 값을 남기지 않고 '계산 실패'로 덮는다."""
    if str(payload["market"]).lower() != "kr":
        return
    try:
        if listing is None:
            from screening import enrich_kr_listing_market_data, fetch_stock_listing
            listing = enrich_kr_listing_market_data(fetch_stock_listing("KRX"))
        as_of = max(r["priceAsOf"] for r in payload["rows"] if r.get("status") == "OK" and r.get("priceAsOf"))
        doc = evaluate(payload["rows"], frames, listing, as_of, folder)
        save_caps(as_of, cap_ranks(listing)[0], folder)
    except Exception as exc:  # noqa: BLE001 - 경고 표시 실패가 스크리닝을 막지 않는다
        log.exception("중소형 위험 신호 계산 실패: %s", exc)
        doc = {"status": "error", "reason": str(exc), "members": {}}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
