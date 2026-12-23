"""
SEPA(미너비니) 추세 템플릿 1차 스크리너
=====================================
한국(코스피/코스닥 시가총액 상위 N종목, 기본 200)과 미국(S&P500 전체
구성종목)을 대상으로 마크 미너비니의 "추세 템플릿(Trend Template)"
8개 조건을 매일 점검한다. 두 시장은 서로 다른 CSV/구글시트 탭으로
완전히 분리되어 저장된다.

중요한 설계 원칙 (임의로 완화하지 말 것)
----------------------------------------
1. TREND TEMPLATE 8개 조건은 "전부 동시 충족(AND)"이 원칙이다. 점수화하거나
   부분 충족을 통과로 처리하지 않는다.
2. TREND TEMPLATE 의 이동평균은 전부 단순이동평균(SMA)만 사용한다. EMA는
   ENTRY/EXIT 관리(EMA10/EMA20)에서만 쓴다.
3. 개별 종목의 데이터가 부족하거나 조회에 실패하면 추정치로 채우지 않고
   "확인 불가"로 표시해 제외한다. v2 지표도 데이터 부족 시 None 을 유지한다.
4. 8번 조건은 IBD RS가 없어 지수 대비 초과수익률 백분위로 계산한 "대체 지표"다.
   공식 판정('전체통과')의 8번 조건은 v2(21·63·126·252 거래일 가중 percentile,
   RS_Score>=80)이며 == v2 TREND_OK 다(v2 단계를 쓸 수 없는 실행은 예외, 아래 참고).
   레거시(3·6·12개월 달력일 단순평균 백분위>=70)는 비교용 참고 컬럼으로 함께 출력한다.
5. look-ahead 금지: 오늘 신호를 계산할 때 미래 봉을 쓰지 않는다.

SEPA Screener v2 (sepa/ 패키지)
------------------------------
기존 "좋은 추세 종목 찾기"에 더해 SETUP(변동성·매물 수축) → READY(피벗 대기) →
ENTRY(확인된 돌파 / 눌림목) → EXIT(FAST_FAIL·TREND_BREAK·PROFIT_ALERT 경고) 단계
를 얹는다. 각 종목은 ``EntryState`` 와 ``ExitState`` 를 별도로 가진다. 모든
임계값은 :mod:`sepa.config` 한 곳에서 온다. 기존 8개 조건·컬럼·시트 탭·대시보드
는 그대로 유지된다 (v2 는 컬럼 추가 방식).

실행 방법
---------
    python screening.py                    # 기본: 한국(KR) 시장만 실행
    python screening.py --market US        # 미국(S&P500) 시장만 실행
    python screening.py --market ALL       # 한국 + 미국 순차 실행
    python screening.py --limit 20         # 개발/테스트용: 유니버스 앞에서 20종목만
    python screening.py --skip-sheets      # 구글시트 업로드 생략, CSV만 저장
    python screening.py --universe-mode legacy_market_cap   # KR 유니버스: 기존 시총 상위
    python screening.py --skip-v2          # v2 단계 생략 (레거시 8조건만)
"""

from __future__ import annotations

import argparse
import ast
import json
import logging
import os
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf

try:
    import FinanceDataReader as fdr
except ImportError as exc:  # pragma: no cover
    print("FinanceDataReader가 설치되어 있지 않습니다. `pip install -r requirements.txt`")
    raise

# SEPA Screener v2 코어 (순수 함수 패키지)
from sepa import regime as v2_regime
from sepa import states as v2_states
from kr_regular_close import regular_close
from sepa import universe as v2_universe
from sepa.config import load_config
from sepa.pipeline import compute_rs_v2, evaluate_stock_v2
from ai_tracker import extend_screening_universe, update_ai_tracker_sheets

# Windows 콘솔(cp949 등)에서도 한글 로그가 깨지지 않도록 UTF-8 강제
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

# ----------------------------------------------------------------------------
# 설정
# ----------------------------------------------------------------------------
TOP_N_DEFAULT = 200

# 넉넉하게 조회할 달력일 수. 200일 SMA + 1개월 추세 확인 + 52주 고저가 +
# 12개월 상대수익률까지 모두 커버하려면 최소 380일 이상의 캘린더 범위가
# 필요하다. 휴장일/공휴일을 감안해 900일(약 2.5년)을 조회한다.
HISTORY_CALENDAR_DAYS = 900

# 최소 필요 거래일 수 (이보다 적으면 데이터 부족으로 "확인 불가" 처리)
#   - SMA200 계산: 200일
#   - SMA200 1개월(20거래일) 추세 확인: +20일
#   - 52주 고저가 / 12개월 상대수익률: 약 252거래일
MIN_TRADING_DAYS = 260

# 200일선이 "최근 20거래일 동안 상승 중"인지 확인할 때 쓰는 lookback
MA_TREND_LOOKBACK = 20

# RS(대체 지표) 계산에 쓰는 기간 (달력일 기준, asof 방식으로 조회)
RS_PERIODS_DAYS = {"3m": 91, "6m": 182, "12m": 365}

# 레거시 RS 백분위 기준 (조건8_RS랭킹70이상_대체지표 참고 컬럼용).
# 공식 '전체통과'는 v2 RS_Score>=80(sepa/config.py rs_min)을 쓴다 — apply_v2_trend_as_pass_all().
RS_RANK_THRESHOLD = 70

# 12개월 상대수익률 계산이 가능하려면 상장/데이터 이력이 최소 이만큼은
# 있어야 한다 (그렇지 않으면 asof가 과거 데이터를 못 찾아 NaN이 됨)
MIN_HISTORY_SPAN_DAYS = 380

MAX_WORKERS_DEFAULT = 8
REQUEST_DELAY_RANGE = (0.15, 0.4)  # 요청 사이 랜덤 딜레이(초) - 레이트리밋 방지
MAX_RETRIES = 3
RETRY_BACKOFF_BASE = 1.6

KOSPI_INDEX_CODE = "KS11"
KOSDAQ_INDEX_CODE = "KQ11"
US_INDEX_CODE = "US500"  # S&P500 지수

OUTPUT_DIR = Path(__file__).resolve().parent / "output"

# ----------------------------------------------------------------------------
# 진입 타이밍 참고 지표 (거래량 / VCP 근사치 / 피벗) 설정
# ----------------------------------------------------------------------------
# 아래 지표들은 8개 조건(추세 템플릿) 판정과는 완전히 별개인 "참고용 부가 정보"다.
# "전체통과(8개AND)" 판정에는 어떤 영향도 주지 않는다.
# VCP(변동성 수축)는 실제 미너비니 방법론(스윙 고점/저점 기반 다중 파동 탐지)의
# 근사치일 뿐이며, 반드시 그렇게 표기한다 (RS를 "대체 지표"로 표기한 것과 동일한 원칙).

VOL_SMA_WINDOW = 50            # 평균 거래량 기준 일수
DRYUP_SHORT_WINDOW = 10        # Dry-up 비율 계산용 단기 평균거래량 일수

VCP_WINDOW_DAYS = 20           # VCP 비교 구간 길이 (4주 = 20거래일)
VCP_CONTRACTION_THRESHOLD = 0.90  # 직전 구간 대비 이 비율 이하로 줄어야 "수축"으로 인정

PIVOT_LOOKBACK_DAYS = 50       # 피벗(베이스 내부 저항선) 탐색 기간 (10주, 당일 제외)
PIVOT_NEAR_LOW = -0.05         # "피벗임박"으로 볼 하한 (피벗 대비 -5%)
PIVOT_NEAR_HIGH = 0.0          # "피벗임박"으로 볼 상한 (피벗 대비 0%, 즉 아직 안 뚫음)

# 셋업 점수 가중치 (초기값 - 임의 설정, 추후 성과 데이터로 튜닝 예정)
# 돌파거래량은 점수에 포함하지 않고, "돌파" 여부를 별도 플래그로 판단한다.
SETUP_SCORE_WEIGHTS = {
    "vcp": 0.30,
    "pivot": 0.30,
    "dryup": 0.20,
    "rs": 0.20,
}

# "돌파" 판정 기준 (피벗 상향 돌파 + 거래량 급증)
BREAKOUT_VOL_RATIO_MIN = 1.5

# --- A. 시장 게이팅 (지수 단위, 8개 조건과 같은 방식으로 지수 자체에 적용) ---
# 조건1: 지수종가 > SMA50 / 조건2: SMA50>SMA150>SMA200 정배열 / 조건3: 200일선 상승중(20거래일 전 대비)
# 3개 다 충족=우호적, 1~2개=중립, 0개=비우호적. 코스피/코스닥/S&P500 각 지수별로 독립 판정한다.
MARKET_GATE_FAVORABLE = "우호적"
MARKET_GATE_NEUTRAL = "중립"
MARKET_GATE_UNFAVORABLE = "비우호적"

# --- B. 종목별 진입 체크리스트 (8/8 통과 종목 대상, 6개 항목 중 충족 개수로 판정) ---
# 6개 전부=GO, 5개=WATCH, 4개 이하=NO-GO. 임계치는 초기 임의값(추후 조정 예정).
# 예전에는 "피벗임박(피벗 아래)"과 "돌파(피벗 위)"를 별개 항목 2개로 세서 7/7이
# 원리적으로 불가능했다(2주간 8/8 통과 1,056종목-일 중 동시 충족 0건 → GO 0건).
# 지금은 이 둘을 "진입 위치/트리거" 하나로 합쳤다.
GO_MIN_COUNT = 6
WATCH_MIN_COUNT = 5
GO_RECENT_BREAKOUT_DAYS = 3            # 최근 N거래일 내 v2 '확인된 돌파'가 있었으면 트리거로 인정
GO_RECENT_BREAKOUT_DIST_MIN_PCT = -5.0  # 그 뒤 v2 피벗거리(%)가 이 범위 안이어야 "유효 구간"
GO_RECENT_BREAKOUT_DIST_MAX_PCT = 5.0   # (하한은 pivot_near 하한과 같고, 상한은 v2 LATE 경계)
GO_RS_THRESHOLD = 85
GO_HIGH52W_POSITION_MIN = -0.10   # 52주 고점 대비 -10% 이내
GO_DRYUP_MAX = 0.7                # 초기값, 조정 예정
GO_SETUP_SCORE_MIN = 7.0          # 초기값, 조정 예정
ENTRY_VERDICT_GO = "GO"
ENTRY_VERDICT_WATCH = "WATCH"
ENTRY_VERDICT_NOGO = "NO-GO"

# --- 대시보드 미니차트 (8/8 통과 종목 전용) ---
CHART_TRADING_DAYS = 252   # 차트에 보여줄 최근 거래일 수 (약 1년)
RSI_PERIOD = 14

# ----------------------------------------------------------------------------
# SEPA Screener v2 설정 (sepa/config.py). 모든 v2 임계값은 여기(및 오버라이드
# 파일/환경변수)에서만 온다. run_market() 에서 CLI 옵션으로 일부를 덮어쓴다.
# ----------------------------------------------------------------------------
SEPA_CFG = load_config()

# v2 결과 dict 키 → CSV/시트/대시보드용 한국어 컬럼명
V2_COLUMN_MAP: dict[str, str] = {
    "trend_ok": "TREND_OK_v2",
    "cond8_v2": "조건8_RS_v2",
    "rs_score": "RS_Score",
    "rs_score_20d_ago": "RS_Score_20일전",
    "rs_change_20d": "RS_20D_Change",
    "rs_line_new_high": "RS_Line_신고가",
    "er21": "ER_21d", "er63": "ER_63d", "er126": "ER_126d", "er252": "ER_252d",
    "high_proximity_ratio": "52주고점근접비율", "high_proximity_tier": "고점근접등급",
    "base_length": "base길이", "range_10_pct": "range10_pct",
    "atr20": "ATR20", "atr60": "ATR60", "atr_contraction_ratio": "ATR수축비율",
    "avg_volume_10": "평균거래량10", "avg_volume_20": "평균거래량20", "avg_volume_50": "평균거래량50",
    "volume_dryup_ratio": "거래량Dryup비율",
    "pivot_price": "피벗가격_v2", "pivot_distance_pct": "피벗거리_pct", "pivot_source": "피벗산출방식",
    "contraction_count": "수축횟수", "contraction_widths": "수축폭목록",
    "setup_ready": "SETUP_READY", "setup_quality_score": "SetupQuality점수",
    "zone": "피벗구간", "confirmed_breakout": "확인된돌파",
    "breakout_volume_ratio": "돌파거래량비율_50", "breakout_clv": "돌파CLV",
    "recent_breakout_days_ago": "최근돌파_며칠전", "pullback": "눌림목",
    "entry_state": "EntryState", "entry_state_reason": "EntryState사유",
    "exit_state": "ExitState", "exit_warnings": "ExitWarnings", "exit_state_reason": "ExitState사유",
    "structural_stop_price": "구조적손절가", "swing_low_price": "스윙저점",
    "initial_risk_pct": "초기리스크_pct", "entry_risk_flag": "진입리스크플래그",
    "market_regime": "시장국면_v2", "breadth_50": "breadth50", "entry_size_factor": "권장진입비중",
}


@dataclass(frozen=True)
class MarketConfig:
    key: str                 # "KR" | "US"
    label: str                # 로그용 표시 이름
    file_prefix: str          # CSV 파일명 접두사
    sheet_tab_prefix: str     # 구글시트 일자별 탭 이름 접두사 ("" = 기존 한국 탭과 동일한 이름 유지)
    summary_sheet_name: str   # 구글시트 누적 요약 탭 이름
    rs_note: str               # 구글시트 안내문구에 들어갈 RS 설명


MARKET_CONFIGS: dict[str, MarketConfig] = {
    "KR": MarketConfig(
        key="KR", label="한국(코스피/코스닥 시총 상위)",
        file_prefix="kr", sheet_tab_prefix="", summary_sheet_name="일별요약",
        rs_note="코스피/코스닥 지수 대비 3·6·12개월 초과수익률의 유니버스 내 백분위",
    ),
    "US": MarketConfig(
        key="US", label="미국(S&P500 전체 구성종목)",
        file_prefix="us", sheet_tab_prefix="US_", summary_sheet_name="US_일별요약",
        rs_note="S&P500 지수 대비 3·6·12개월 초과수익률의 유니버스 내 백분위",
    ),
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("sepa_screener")


# ----------------------------------------------------------------------------
# 데이터 구조
# ----------------------------------------------------------------------------
@dataclass
class StockResult:
    code: str
    name: str
    market: str
    marcap: Optional[float] = None
    status: str = "OK"  # OK | 확인불가
    exclude_reason: str = ""

    close: Optional[float] = None
    change_pct: Optional[float] = None  # 전일 종가 대비 당일 등락률
    sma50: Optional[float] = None
    sma150: Optional[float] = None
    sma200: Optional[float] = None
    high_52w: Optional[float] = None
    low_52w: Optional[float] = None
    high52w_position: Optional[float] = None  # 종가/52주최고가 - 1 (참고용)

    cond1_above_150_200: Optional[bool] = None
    cond2_150_above_200: Optional[bool] = None
    cond3_200_rising: Optional[bool] = None
    cond4_50_above_150_200: Optional[bool] = None
    cond5_above_50: Optional[bool] = None
    cond6_30pct_above_low: Optional[bool] = None
    cond7_within_25pct_high: Optional[bool] = None

    rs_3m: Optional[float] = None
    rs_6m: Optional[float] = None
    rs_12m: Optional[float] = None
    rs_raw: Optional[float] = None
    rs_percentile: Optional[float] = None
    cond8_rs_rank: Optional[bool] = None
    rs_momentum_diff: Optional[float] = None  # RS_3M - RS_12M (참고용)
    rs_rising: Optional[bool] = None          # RS_3M > RS_6M > RS_12M (참고용)

    met_count: Optional[int] = None  # 참고용: 8개 중 몇 개를 충족했는지 (통과 판정은 여전히 8개 AND)
    pass_all: Optional[bool] = None

    # --- 진입 타이밍 참고 지표 (8개 조건 판정과 무관, 참고용) ---
    volume: Optional[float] = None
    vol_sma50: Optional[float] = None
    dryup_ratio: Optional[float] = None
    breakout_vol_ratio: Optional[float] = None
    vcp_ratio: Optional[float] = None          # 근사치 (스윙 파동 탐지가 아닌 고정 4주 구간 비교)
    vcp_forming: Optional[bool] = None
    pivot: Optional[float] = None
    pivot_position: Optional[float] = None
    pivot_near: Optional[bool] = None
    setup_score: Optional[float] = None        # 참고용 셋업 점수(0~10) = VCP30%+Pivot30%+Dryup20%+RS20%. 매수 신호 아님
    breakout_signal: Optional[bool] = None      # "돌파" 표시 (피벗 상향 돌파 + 거래량 1.5배 이상)

    # --- A. 시장 게이팅 (지수 단위, 참고용) ---
    market_gate_status: Optional[str] = None    # 우호적/중립/비우호적 (이 종목이 속한 지수 기준)

    # --- B. 종목별 진입 체크리스트 (8/8 통과 종목에만 계산, 참고용) ---
    entry_checklist_count: Optional[int] = None  # 6개 항목 중 충족 개수
    entry_verdict: Optional[str] = None          # GO / WATCH / NO-GO
    entry_verdict_reason: Optional[str] = None   # 판정 근거 (트리거 종류, v2 GO 승격 등)

    # --- SEPA Screener v2 ---
    avg_trading_value_20: Optional[float] = None  # 최근 20거래일 평균 거래대금 (원, KR)
    in_universe: bool = True                       # 유동성 필터 통과 여부 (US/legacy 는 항상 True)
    v2: dict = field(default_factory=dict)         # sepa.pipeline.evaluate_stock_v2() 결과 + 시장국면


# ----------------------------------------------------------------------------
# 유틸: 재시도 포함 데이터 조회
# ----------------------------------------------------------------------------
def _latest_closed_kr_session(now: Optional[datetime] = None) -> pd.Timestamp:
    """현재 시각 기준 이미 마감했어야 하는 가장 최근 한국 평일을 반환한다.

    공휴일 달력을 추정하지 않는다. 공휴일이면 기본/보조 소스가 모두 같은 마지막
    실제 거래일을 반환하므로 더 최신인 데이터만 선택한다.
    """
    now = now or datetime.now(ZoneInfo("Asia/Seoul"))
    day = pd.Timestamp(now.date())
    if (now.hour, now.minute) < (15, 40):
        day -= pd.Timedelta(days=1)
    while day.weekday() >= 5:
        day -= pd.Timedelta(days=1)
    return day


def _kr_yahoo_symbols(code: str, market: Optional[str]) -> list[str]:
    """한국 종목/지수를 조회할 Yahoo Finance 심볼 후보를 반환한다."""
    code = str(code)
    if code == KOSPI_INDEX_CODE:
        return ["^KS11"]
    if code == KOSDAQ_INDEX_CODE:
        return ["^KQ11"]
    if not code.isdigit():
        return []
    code = code.zfill(6)
    if market == "KOSPI":
        return [f"{code}.KS"]
    if market in ("KOSDAQ", "KOSDAQ GLOBAL"):
        return [f"{code}.KQ"]
    # AI 관찰목록처럼 시장값이 단순 KR이거나 비어 있는 경우 양쪽을 조회해
    # 실제로 존재하면서 가장 최신인 심볼을 선택한다.
    if market in ("KR", None, ""):
        return [f"{code}.KS", f"{code}.KQ"]
    return []


def _latest_closed_us_session(now: Optional[datetime] = None) -> pd.Timestamp:
    """Latest potentially closed US weekday; actual holidays come from source data."""
    zone = ZoneInfo("America/New_York")
    now = (now or datetime.now(zone)).astimezone(zone)
    day = pd.Timestamp(now.date())
    if (now.hour, now.minute) < (16, 10):
        day -= pd.Timedelta(days=1)
    while day.weekday() >= 5:
        day -= pd.Timedelta(days=1)
    return day


def _closed_us_history(code: str, start: str, primary: Optional[pd.DataFrame]) -> pd.DataFrame:
    """Refresh lagging FDR quotes without admitting a partial US daily candle."""
    cutoff = _latest_closed_us_session()

    def closed(frame):
        if frame is None or frame.empty:
            return pd.DataFrame()
        dates = pd.to_datetime(frame.index).tz_localize(None).normalize()
        return frame.loc[dates <= cutoff].dropna(subset=["Close"])

    best = closed(primary)
    best_day = _last_price_date(best) if not best.empty else None
    if best_day is not None and best_day >= cutoff:
        return best
    symbol = "^GSPC" if code == US_INDEX_CODE else code
    try:
        fallback = closed(_download_yahoo_history(symbol, start))
        if not fallback.empty:
            fallback_day = _last_price_date(fallback)
            if best_day is None or fallback_day > best_day:
                logger.warning("[%s] 미국 시세 기준일 %s -> %s 보완", code, best_day, fallback_day)
                best = fallback
    except Exception as exc:  # preserve actual last close; never relabel its date
        logger.warning("[%s] 미국 최신 종가 보완 실패: %s", code, exc)
    if best.empty:
        raise RuntimeError(f"{code} 마감된 미국 종가 없음")
    return best


def _kr_yahoo_symbol(code: str, market: Optional[str]) -> Optional[str]:
    """하위 호환용 단일 심볼 반환."""
    symbols = _kr_yahoo_symbols(code, market)
    return symbols[0] if symbols else None


def _download_yahoo_history(symbol: str, start: str) -> pd.DataFrame:
    """yfinance 단일 심볼 결과를 screening.py 표준 OHLCV 형태로 정규화한다."""
    frame = yf.download(
        symbol, start=start, auto_adjust=False, progress=False, threads=False,
    )
    if frame is None or frame.empty:
        raise ValueError("Yahoo Finance 빈 데이터프레임 반환")
    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)
    frame.index = pd.to_datetime(frame.index)
    if getattr(frame.index, "tz", None) is not None:
        frame.index = frame.index.tz_localize(None)
    return frame


def _download_naver_history(code: str, start: str, cutoff: pd.Timestamp) -> pd.DataFrame:
    """Fetch recent Korean daily OHLCV directly from Naver's chart endpoint."""
    symbol = {
        KOSPI_INDEX_CODE: "KOSPI",
        KOSDAQ_INDEX_CODE: "KOSDAQ",
    }.get(str(code), str(code).zfill(6) if str(code).isdigit() else None)
    if not symbol:
        raise ValueError("Naver 국내 심볼 매핑 불가")
    start_day = max(pd.Timestamp(start).normalize(), cutoff - pd.Timedelta(days=35))
    params = {
        "symbol": symbol,
        "requestType": 1,
        "startTime": start_day.strftime("%Y%m%d"),
        "endTime": cutoff.strftime("%Y%m%d"),
        "timeframe": "day",
    }
    endpoints = (
        "https://m.stock.naver.com/front-api/v1/external/chart/domestic/info",
        "https://m.stock.naver.com/front-api/external/chart/domestic/info",
    )
    last_exc: Optional[Exception] = None
    for endpoint in endpoints:
        try:
            response = requests.get(
                endpoint, params=params, headers={"User-Agent": "Mozilla/5.0"}, timeout=12
            )
            response.raise_for_status()
            data = ast.literal_eval(response.text.strip())
            if not isinstance(data, list) or len(data) < 2:
                raise ValueError("Naver 차트 데이터 없음")
            columns = [str(value).strip() for value in data[0]]
            frame = pd.DataFrame(data[1:], columns=columns)
            if "날짜" not in frame.columns:
                raise ValueError("Naver 차트 날짜 열 누락")
            frame.index = pd.to_datetime(frame.pop("날짜"), format="%Y%m%d", errors="coerce")
            frame = frame.loc[frame.index.notna()]
            return _normalize_pykrx_history(frame)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    raise RuntimeError(f"Naver 차트 조회 실패: {last_exc}")


def _last_price_date(frame: pd.DataFrame) -> pd.Timestamp:
    valid = frame.dropna(subset=["Close"]) if "Close" in frame.columns else frame
    if valid.empty:
        raise ValueError("유효한 종가 없음")
    return pd.Timestamp(valid.index.max()).tz_localize(None).normalize()


@lru_cache(maxsize=8)
def _latest_krx_market_snapshot(cutoff_day: str) -> tuple[pd.Timestamp, pd.DataFrame]:
    """Return the latest actual KRX session and its all-market OHLCV snapshot.

    This is the authoritative last-resort close for Korean symbols when both
    FDR and Yahoo are delayed. Looking backwards for a non-empty KRX snapshot
    also distinguishes a genuine exchange holiday from a stale vendor feed.
    """
    from pykrx import stock as pykrx_stock

    cutoff = pd.Timestamp(cutoff_day).normalize()
    last_exc: Optional[Exception] = None
    for offset in range(15):
        day = cutoff - pd.Timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        frames = []
        error_count = 0
        for board in ("KOSPI", "KOSDAQ"):
            try:
                frame = pykrx_stock.get_market_ohlcv_by_ticker(
                    day.strftime("%Y%m%d"), market=board
                )
                if frame is not None and not frame.empty:
                    frames.append(frame)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                error_count += 1
        if frames:
            snapshot = pd.concat(frames)
            snapshot.index = snapshot.index.astype(str).str.zfill(6)
            snapshot = snapshot[~snapshot.index.duplicated(keep="last")]
            if len(snapshot) >= 100:
                return day, snapshot
        # KRX가 요청 자체를 거부하면 날짜를 바꿔 반복 호출하지 않는다. 빈 정상
        # 응답(휴장일)만 다음 평일로 거슬러 올라간다.
        if error_count == 2:
            break
    logger.info("KRX OHLCV 스냅샷 사용 불가: %s", last_exc)
    return pd.NaT, pd.DataFrame()


def _normalize_pykrx_history(frame: pd.DataFrame) -> pd.DataFrame:
    rename = {"시가": "Open", "고가": "High", "저가": "Low", "종가": "Close", "거래량": "Volume"}
    out = frame.rename(columns=rename).copy()
    required = ["Open", "High", "Low", "Close", "Volume"]
    if out.empty or any(column not in out.columns for column in required):
        raise ValueError("pykrx OHLCV 열 누락")
    out.index = pd.to_datetime(out.index).tz_localize(None).normalize()
    return out[required].apply(pd.to_numeric, errors="coerce")


def _download_pykrx_latest(code: str, market: Optional[str], cutoff: pd.Timestamp) -> pd.DataFrame:
    """Fetch one authoritative latest KRX row for a stock or benchmark index."""
    from pykrx import stock as pykrx_stock

    session, snapshot = _latest_krx_market_snapshot(cutoff.date().isoformat())
    if pd.isna(session) or snapshot.empty:
        raise ValueError("pykrx 최신 스냅샷 사용 불가")
    index_ticker = {KOSPI_INDEX_CODE: "1001", KOSDAQ_INDEX_CODE: "2001"}.get(str(code))
    if index_ticker:
        frame = pykrx_stock.get_index_ohlcv_by_date(
            session.strftime("%Y%m%d"), session.strftime("%Y%m%d"), index_ticker
        )
        return _normalize_pykrx_history(frame)

    ticker = str(code).zfill(6)
    if ticker not in snapshot.index:
        raise ValueError(f"pykrx 최신 스냅샷에 {ticker} 없음")
    row = snapshot.loc[ticker]
    frame = pd.DataFrame(
        {
            "Open": [row.get("시가")],
            "High": [row.get("고가")],
            "Low": [row.get("저가")],
            "Close": [row.get("종가")],
            "Volume": [row.get("거래량")],
        },
        index=pd.DatetimeIndex([session]),
    )
    return _normalize_pykrx_history(frame)


def _merge_price_patch(history: pd.DataFrame, patch: pd.DataFrame) -> pd.DataFrame:
    merged = pd.concat([history, patch], axis=0, sort=False)
    merged.index = pd.to_datetime(merged.index).tz_localize(None)
    return merged[~merged.index.duplicated(keep="last")].sort_index()


def fetch_price_history(code: str, start: str, market: Optional[str] = None) -> pd.DataFrame:
    """가격 이력. 한국 종목은 애프터마켓 가격이 섞이지 않게 정규장 종가로 맞춘다."""
    frame = _fetch_price_history(code, start, market)
    if market == "US":
        from us_regular import fill
        return fill(code, frame, _latest_closed_us_session())
    return regular_close(frame, code, market)


def _fetch_price_history(code: str, start: str, market: Optional[str] = None) -> pd.DataFrame:
    """가격 이력을 조회하고, 한국 시세가 늦으면 Yahoo의 더 최신 데이터를 사용한다."""
    last_exc: Optional[Exception] = None
    primary: Optional[pd.DataFrame] = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            time.sleep(random.uniform(*REQUEST_DELAY_RANGE))
            primary = fdr.DataReader(code, start)
            if primary is None or primary.empty:
                raise ValueError("빈 데이터프레임 반환")
            break
        except Exception as exc:  # noqa: BLE001 - 개별 종목 실패는 전체를 죽이면 안 됨
            last_exc = exc
            wait = (RETRY_BACKOFF_BASE ** attempt) + random.uniform(0, 0.5)
            logger.warning(
                "[%s] 조회 실패 (attempt %d/%d): %s -> %.1fs 후 재시도",
                code, attempt, MAX_RETRIES, exc, wait,
            )
            time.sleep(wait)
    if market == "US":
        return _closed_us_history(code, start, primary)
    if primary is None:
        raise RuntimeError(f"{code} 조회 최종 실패: {last_exc}")

    yahoo_symbols = _kr_yahoo_symbols(code, market)
    if not yahoo_symbols:
        return primary

    cutoff = _latest_closed_kr_session()
    primary = primary.loc[pd.to_datetime(primary.index).tz_localize(None).normalize() <= cutoff]
    primary_day = _last_price_date(primary)
    if primary_day >= cutoff:
        return primary

    # FinanceDataReader의 한국 시세원이 하루 이상 늦는 경우가 있어, 그때만
    # Yahoo 후보를 조회한다. 당일 장중 봉은 버리고 마감된 거래일까지만 비교한다.
    best = primary
    best_day = primary_day
    for yahoo_symbol in yahoo_symbols:
        try:
            fallback = _download_yahoo_history(yahoo_symbol, start)
            fallback = fallback.loc[
                pd.to_datetime(fallback.index).tz_localize(None).normalize() <= cutoff
            ]
            fallback_day = _last_price_date(fallback)
            if fallback_day > best_day:
                best, best_day = fallback, fallback_day
        except Exception as exc:  # noqa: BLE001 - 한 후보 실패 시 다음 후보 조회
            logger.info("[%s] Yahoo 후보 %s 조회 불가: %s", code, yahoo_symbol, exc)

    if best_day < cutoff:
        try:
            naver = _download_naver_history(code, start, cutoff)
            naver_day = _last_price_date(naver)
            if naver_day > best_day:
                best = _merge_price_patch(best, naver)
                best_day = naver_day
        except Exception as exc:  # noqa: BLE001
            logger.info("[%s] Naver 차트 최신 종가 보완 불가: %s", code, exc)

    krx_day: Optional[pd.Timestamp] = None
    if best_day < cutoff:
        try:
            krx_patch = _download_pykrx_latest(code, market, cutoff)
            krx_day = _last_price_date(krx_patch)
            if krx_day > best_day:
                best = _merge_price_patch(best, krx_patch)
                best_day = krx_day
        except Exception as exc:  # noqa: BLE001 - 종목 단위 실패는 확인불가로 남긴다.
            logger.info("[%s] pykrx 최신 종가 보완 불가: %s", code, exc)

    if best_day > primary_day:
        logger.warning(
            "[%s] 기본 시세가 %s까지여서 보조 소스로 %s까지 보완",
            code, primary_day.date(), best_day.date(),
        )
        return best
    if krx_day == best_day and best_day < cutoff:
        logger.info(
            "[%s] KRX가 확인한 마지막 실제 거래일은 %s (평일 기대일 %s)",
            code, best_day.date(), cutoff.date(),
        )
        return best
    logger.warning(
        "[%s] 한국 시세 최신일 확인 필요: 기본/보조 모두 %s (마감 기대일 %s)",
        code, primary_day.date(), cutoff.date(),
    )
    return primary


def _merge_kr_market_snapshot(listing: pd.DataFrame, snapshot: pd.DataFrame) -> pd.DataFrame:
    """pykrx의 최근 거래일 시총/거래대금을 FDR 종목 목록에 코드 기준으로 보완한다."""
    if snapshot is None or snapshot.empty:
        return listing
    out = listing.copy()
    out["Code"] = out["Code"].astype(str).str.zfill(6)
    snap = snapshot.copy()
    snap.index = snap.index.astype(str).str.zfill(6)
    for target, source in (("Marcap", "시가총액"), ("Amount", "거래대금")):
        source_col = target if target in snap.columns else source
        if source_col not in snap.columns:
            continue
        values = pd.to_numeric(snap[source_col], errors="coerce")
        mapped = out["Code"].map(values)
        current = (pd.to_numeric(out[target], errors="coerce")
                   if target in out.columns else pd.Series(np.nan, index=out.index))
        out[target] = current.where(current > 0, mapped)
    return out


def _number_from_naver(value) -> float:
    """네이버의 숫자/한국 단위 문자열(조·억)을 원 단위 숫자로 변환한다."""
    if value is None:
        return float("nan")
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text or text in ("-", "N/A"):
        return float("nan")
    total = 0.0
    matched = False
    import re
    jo = re.search(r"([0-9.]+)조", text)
    eok = re.search(r"([0-9.]+)억", text)
    if jo:
        total += float(jo.group(1)) * 1_000_000_000_000
        matched = True
    if eok:
        total += float(eok.group(1)) * 100_000_000
        matched = True
    if matched:
        return total
    cleaned = re.sub(r"[^0-9.+-]", "", text)
    try:
        return float(cleaned)
    except ValueError:
        return float("nan")


def _find_naver_stock_rows(payload) -> list[dict]:
    """응답 스키마가 바뀌어도 종목코드가 든 가장 큰 배열을 찾는다."""
    found: list[list[dict]] = []

    def walk(obj):
        if isinstance(obj, list):
            rows = [x for x in obj if isinstance(x, dict)]
            if rows and any(
                any(k in row for k in ("itemCode", "itemcode", "code", "stockCode", "reutersCode"))
                for row in rows
            ):
                found.append(rows)
            for item in obj:
                walk(item)
        elif isinstance(obj, dict):
            for value in obj.values():
                walk(value)

    walk(payload)
    return max(found, key=len) if found else []


def fetch_naver_kr_market_snapshot() -> pd.DataFrame:
    """네이버 금융의 KOSPI·KOSDAQ 시가총액 순위로 장전 후보 스냅샷을 만든다."""
    headers = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
                      "AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1",
        "Referer": "https://m.stock.naver.com/",
    }
    records: dict[str, dict] = {}
    for market in ("KOSPI", "KOSDAQ"):
        for page in range(1, 21):
            rows = []
            errors = []
            candidates = [
                (
                    f"https://m.stock.naver.com/api/stocks/marketValue/{market}",
                    {"page": page, "pageSize": 100},
                ),
                (
                    "https://m.stock.naver.com/front-api/stock/domestic/stockList",
                    {"sortType": "marketValue", "category": market,
                     "page": page, "pageSize": 100},
                ),
                (
                    "https://m.stock.naver.com/api/json/sise/siseListJson.nhn",
                    {"menu": "market_sum", "sosok": 0 if market == "KOSPI" else 1,
                     "page": page, "pageSize": 100},
                ),
            ]
            for url, params in candidates:
                try:
                    response = requests.get(url, params=params, headers=headers, timeout=15)
                    response.raise_for_status()
                    rows = _find_naver_stock_rows(response.json())
                    if rows:
                        break
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{url}: {exc}")
            if not rows:
                if page == 1:
                    raise RuntimeError("; ".join(errors) or f"{market} 목록 응답에 종목 없음")
                break
            before = len(records)
            for rank, row in enumerate(rows):
                code = str(
                    row.get("itemCode") or row.get("itemcode") or row.get("code") or
                    row.get("stockCode") or row.get("reutersCode") or ""
                ).split(".")[0].zfill(6)
                if not code.isdigit() or len(code) != 6:
                    continue
                marcap = _number_from_naver(
                    row.get("marketValue") or row.get("marketCap") or
                    row.get("marketValueHangeul") or row.get("market_sum") or row.get("marketSum")
                )
                amount = _number_from_naver(
                    row.get("accumulatedTradingValue") or row.get("tradingValue")
                )
                # 목록은 시총 내림차순이다. 표시값 파싱이 불가능해도 후보 순서는
                # 보존하되, 화면에 가짜 시총을 노출하지 않도록 NaN으로 둔다.
                records[code] = {"Code": code, "Marcap": marcap, "Amount": amount,
                                 "Market": market, "_rank": (page - 1) * 100 + rank}
            if len(records) == before or len(rows) < 100:
                break

    if len(records) < 100:
        raise RuntimeError(f"네이버 한국 시총 목록이 {len(records)}종목뿐입니다")
    frame = pd.DataFrame(records.values()).set_index("Code")
    # Marcap 문자열 형식 변경으로 파싱이 안 된 경우에도 순위 후보를 복구할 수
    # 있도록 내부 선별용 값만 부여한다(실제 결과 Marcap은 기존 값이 있으면 유지).
    missing = ~(pd.to_numeric(frame["Marcap"], errors="coerce") > 0)
    if missing.any():
        frame.loc[missing, "Marcap"] = (
            len(frame) - frame.loc[missing, "_rank"].astype(float)
        ) * 100_000_000
    return frame


def enrich_kr_listing_market_data(listing: pd.DataFrame) -> pd.DataFrame:
    """FDR의 장전 시총/거래대금 결측을 pykrx 최근 실제 거래일 값으로 보완한다."""
    required = min(SEPA_CFG.universe.kr_liquidity_candidate_n, len(listing))
    amount = pd.to_numeric(listing.get("Amount"), errors="coerce")
    marcap = pd.to_numeric(listing.get("Marcap"), errors="coerce")
    amount_valid = int((amount > 0).sum()) if amount is not None else 0
    marcap_valid = int((marcap > 0).sum()) if marcap is not None else 0
    if max(amount_valid, marcap_valid) >= required:
        return listing

    try:
        naver_snapshot = fetch_naver_kr_market_snapshot()
        logger.warning(
            "FDR 장전 시총/거래대금 결측 — 네이버 시총 목록 %d종목으로 보완",
            len(naver_snapshot),
        )
        repaired = _merge_kr_market_snapshot(listing, naver_snapshot)
        repaired_valid = int((pd.to_numeric(repaired.get("Marcap"), errors="coerce") > 0).sum())
        if repaired_valid >= required:
            return repaired
        logger.warning("네이버 보완 후 시총 유효값이 %d/%d로 부족", repaired_valid, required)
    except Exception as exc:  # noqa: BLE001
        logger.warning("네이버 KR 시총 목록 보완 실패: %s", exc)

    try:
        from pykrx import stock as pykrx_stock
        today = datetime.now(ZoneInfo("Asia/Seoul")).date()
        last_exc: Optional[Exception] = None
        for offset in range(1, 15):
            day = today - timedelta(days=offset)
            if day.weekday() >= 5:
                continue
            try:
                snapshot = pykrx_stock.get_market_cap_by_ticker(
                    day.strftime("%Y%m%d"), market="ALL"
                )
                if snapshot is not None and len(snapshot) >= 100:
                    logger.warning(
                        "FDR 장전 시총/거래대금 결측 — pykrx %s 스냅샷 %d종목으로 보완",
                        day.isoformat(), len(snapshot),
                    )
                    return _merge_kr_market_snapshot(listing, snapshot)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
        raise RuntimeError(f"최근 KRX 시가총액 스냅샷 조회 실패: {last_exc}")
    except Exception as exc:  # noqa: BLE001
        logger.error("KR 시총/거래대금 보완 실패: %s", exc)
        return listing


def fetch_stock_listing(market: str, attempts: Optional[int] = None) -> pd.DataFrame:
    """fdr.StockListing을 재시도와 함께 호출한다 (유니버스 조회는 실패 시 전체가 죽으므로 특히 중요).
    attempts로 재시도 횟수를 늘릴 수 있다(기본 MAX_RETRIES)."""
    last_exc: Optional[Exception] = None
    total = attempts or MAX_RETRIES
    for attempt in range(1, total + 1):
        try:
            listing = fdr.StockListing(market)
            if listing is None or listing.empty:
                raise ValueError("빈 목록 반환")
            return listing
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            wait = (RETRY_BACKOFF_BASE ** attempt) + random.uniform(0, 1.0)
            logger.warning(
                "종목 목록(%s) 조회 실패 (attempt %d/%d): %s -> %.1fs 후 재시도",
                market, attempt, total, exc, wait,
            )
            time.sleep(wait)
    if market == "KRX":
        # KRX 점검·장애로 목록 자체를 못 받을 때: 네이버 금융 대체 목록(코스피·코스닥)으로 이어간다.
        # frame.attrs["source"] == "naver-fallback"으로 표시되어 소비자가 정밀도 한계를 알 수 있다.
        try:
            from naver_listing import naver_kr_listing
            logger.error("종목 목록(KRX) 조회 최종 실패(%s) — 네이버 대체 목록 사용", last_exc)
            return naver_kr_listing()
        except Exception as exc:  # noqa: BLE001
            logger.error("네이버 대체 목록도 실패: %s", exc)
    raise RuntimeError(f"종목 목록({market}) 조회 최종 실패: {last_exc}")


def get_universe_kr(top_n: int) -> pd.DataFrame:
    """코스피/코스닥 시가총액 상위 top_n 종목 목록을 가져온다."""
    logger.info("KRX 전체 종목 목록 조회 중...")
    listing = fetch_stock_listing("KRX")

    # KOSDAQ GLOBAL은 코스닥 내 세그먼트이므로 코스닥에 포함, KONEX는 제외
    listing = listing[listing["Market"].isin(["KOSPI", "KOSDAQ", "KOSDAQ GLOBAL"])].copy()
    listing["Market"] = listing["Market"].replace({"KOSDAQ GLOBAL": "KOSDAQ"})

    # 우선주/스팩/리츠 등은 시가총액 랭킹에서 원칙적으로 제외 대상이 아니므로
    # (사용자가 별도 요청하지 않았음) 그대로 둔다. 다만 시총 결측치는 제외.
    listing = listing.dropna(subset=["Marcap"])
    listing = listing.sort_values("Marcap", ascending=False)
    listing = listing.head(top_n).reset_index(drop=True)
    logger.info("유니버스 확정: %d종목 (코스피+코스닥 시총 상위)", len(listing))
    return listing[["Code", "Name", "Market", "Marcap"]]


# fdr.StockListing('S&P500')이 복수클래스 주식의 점(.)을 제거해서 내려주는데,
# 정작 시세 조회(야후 파이낸스 백엔드)는 하이픈 표기를 요구해서 그대로 두면
# "확인불가"로 빠진다. S&P500 내 해당 종목은 아래 두 개뿐이라 명시적으로 보정한다.
US_TICKER_OVERRIDES = {
    "BRKB": "BRK-B",  # Berkshire Hathaway
    "BFB": "BF-B",    # Brown-Forman
}


def get_universe_us() -> pd.DataFrame:
    """S&P500 전체 구성종목 목록을 가져온다 (시가총액 데이터는 이 소스에서 제공하지 않음)."""
    logger.info("S&P500 구성종목 목록 조회 중...")
    listing = fetch_stock_listing("S&P500")
    listing = listing.rename(columns={"Symbol": "Code"})
    listing["Code"] = listing["Code"].replace(US_TICKER_OVERRIDES)
    listing["Market"] = "US"
    listing["Marcap"] = np.nan  # 무료 소스 한계로 시총 데이터 없음 (전체 구성종목을 그대로 스크리닝)
    listing = listing.dropna(subset=["Code", "Name"]).reset_index(drop=True)
    logger.info("유니버스 확정: %d종목 (S&P500 전체 구성종목)", len(listing))
    return listing[["Code", "Name", "Market", "Marcap"]]


def asof_price(series: pd.Series, target_date: pd.Timestamp) -> Optional[float]:
    """target_date 시점 또는 그 이전 가장 가까운 값을 반환. 없으면 None."""
    try:
        val = series.asof(target_date)
    except Exception:  # noqa: BLE001
        return None
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return None
    return float(val)


# ----------------------------------------------------------------------------
# 종목 1개 처리
# ----------------------------------------------------------------------------
def evaluate_stock(code: str, name: str, market: str, marcap: float, start_date: str) -> tuple[StockResult, Optional[pd.DataFrame]]:
    """
    한 종목에 대해 TREND TEMPLATE 조건 1~7번을 판정한다.
    (8번 RS 와 v2 지표는 전체 유니버스가 모여야 백분위를 매길 수 있으므로 이
    함수에서는 정규화한 OHLCV DataFrame 을 함께 반환한다. run_screening() 이
    이 데이터를 재사용해 RS·SETUP·ENTRY·EXIT 를 계산한다 — 재조회 없음.)
    """
    result = StockResult(code=code, name=name, market=market, marcap=marcap)

    try:
        df = fetch_price_history(code, start_date, market=market)
    except Exception as exc:  # noqa: BLE001
        result.status = "확인불가"
        result.exclude_reason = f"데이터 조회 실패: {exc}"
        return result, None

    df = df.sort_index()
    df = df[~df.index.duplicated(keep="last")]
    # 데이터 소스가 드물게 특정일 OHLC를 통째로 NaN으로 반환하는 경우가 있음
    # (예: 당일 장중 미확정 데이터, 소스 자체의 결측일). 그 하루만 건너뛴다.
    df = df.dropna(subset=["Close", "High", "Low"])

    # v2 가 재사용할 정규화 OHLCV (Open/Volume 이 없으면 안전한 대체값)
    ohlcv = pd.DataFrame(index=df.index)
    ohlcv["Open"] = df["Open"].astype(float) if "Open" in df.columns else df["Close"].astype(float)
    ohlcv["High"] = df["High"].astype(float)
    ohlcv["Low"] = df["Low"].astype(float)
    ohlcv["Close"] = df["Close"].astype(float)
    ohlcv["Volume"] = df["Volume"].astype(float) if "Volume" in df.columns else np.nan
    if "Volume" in df.columns:
        result.avg_trading_value_20 = v2_universe.avg_trading_value_20(
            ohlcv["Close"], ohlcv["Volume"])

    if len(df) < MIN_TRADING_DAYS:
        result.status = "확인불가"
        result.exclude_reason = f"거래일 데이터 부족 ({len(df)}일 < 최소 {MIN_TRADING_DAYS}일, 상장 이력 짧음 등)"
        return result, None

    span_days = (df.index[-1] - df.index[0]).days
    if span_days < MIN_HISTORY_SPAN_DAYS:
        result.status = "확인불가"
        result.exclude_reason = f"데이터 이력 기간 부족 ({span_days}일 < 최소 {MIN_HISTORY_SPAN_DAYS}일)"
        return result, None

    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)

    sma50 = close.rolling(50).mean()
    sma150 = close.rolling(150).mean()
    sma200 = close.rolling(200).mean()

    if pd.isna(sma200.iloc[-1]) or pd.isna(sma150.iloc[-1]) or pd.isna(sma50.iloc[-1]):
        result.status = "확인불가"
        result.exclude_reason = "이동평균 계산 불가 (데이터 결측)"
        return result, None

    if len(sma200) <= MA_TREND_LOOKBACK or pd.isna(sma200.iloc[-1 - MA_TREND_LOOKBACK]):
        result.status = "확인불가"
        result.exclude_reason = "200일선 추세 판정 불가 (데이터 부족)"
        return result, None

    last_close = float(close.iloc[-1])
    prev_close = float(close.iloc[-2])
    change_pct = last_close / prev_close - 1.0 if prev_close > 0 else None
    last_sma50 = float(sma50.iloc[-1])
    last_sma150 = float(sma150.iloc[-1])
    last_sma200 = float(sma200.iloc[-1])
    sma200_1m_ago = float(sma200.iloc[-1 - MA_TREND_LOOKBACK])

    # 52주 고저가: 최근 252거래일(대략 52주) 기준, 일중 고가/저가 사용
    window = min(SEPA_CFG.trend.week52_window, len(df))
    high_52w = float(high.iloc[-window:].max())
    low_52w = float(low.iloc[-window:].min())

    result.close = last_close
    result.change_pct = change_pct
    result.sma50 = last_sma50
    result.sma150 = last_sma150
    result.sma200 = last_sma200
    result.high_52w = high_52w
    result.low_52w = low_52w
    result.high52w_position = last_close / high_52w - 1.0  # 예: -0.042 = 52주 고점 대비 -4.2%

    # --- 조건 1~7 ---
    result.cond1_above_150_200 = (last_close > last_sma150) and (last_close > last_sma200)
    result.cond2_150_above_200 = last_sma150 > last_sma200
    result.cond3_200_rising = last_sma200 > sma200_1m_ago
    result.cond4_50_above_150_200 = (last_sma50 > last_sma150) and (last_sma50 > last_sma200)
    result.cond5_above_50 = last_close > last_sma50
    result.cond6_30pct_above_low = last_close >= low_52w * SEPA_CFG.trend.low_52w_mult
    # 52주 고가 대비 25% 이내(=고가의 75% 이상). 이전 코드의 "<= high*1.25"는
    # close가 high_52w를 넘을 수 없어 사실상 항상 참인 트리비얼 조건이었음(버그 수정).
    result.cond7_within_25pct_high = last_close >= high_52w * SEPA_CFG.trend.high_52w_mult

    # --- 진입 타이밍 참고 지표 (레거시. 8개 조건과 무관, 참고용) ---
    if "Volume" in df.columns:
        volume = df["Volume"].astype(float)
        compute_timing_metrics(result, high, low, close, volume)

    return result, ohlcv


def compute_timing_metrics(result: StockResult, high: pd.Series, low: pd.Series,
                            close: pd.Series, volume: pd.Series) -> None:
    """거래량/VCP(근사치)/피벗 등 진입 타이밍 참고 지표를 계산해 result에 채운다.
    여기서 계산되는 값들은 8개 조건 판정에 전혀 관여하지 않는 부가 정보다."""
    n = len(close)

    # 거래량이 0이거나 결측인 구간이 있으면(일부 종목의 저유동성 구간 등) 계산을 건너뛴다.
    if volume.iloc[-VOL_SMA_WINDOW:].isna().any() or (volume.iloc[-VOL_SMA_WINDOW:] <= 0).all():
        return

    last_volume = float(volume.iloc[-1])
    vol_sma50 = float(volume.rolling(VOL_SMA_WINDOW).mean().iloc[-1])
    result.volume = last_volume
    result.vol_sma50 = vol_sma50

    if vol_sma50 > 0:
        vol_sma_short = float(volume.rolling(DRYUP_SHORT_WINDOW).mean().iloc[-1])
        result.dryup_ratio = vol_sma_short / vol_sma50
        result.breakout_vol_ratio = last_volume / vol_sma50

    # --- VCP 수축 근사치: 4주(20거래일) 구간 3개의 고저폭(%)을 순차 비교 ---
    if n >= VCP_WINDOW_DAYS * 3:
        def range_pct(lo: int, hi: int) -> Optional[float]:
            seg_high = float(high.iloc[lo:hi].max())
            seg_low = float(low.iloc[lo:hi].min())
            if seg_high <= 0:
                return None
            return (seg_high - seg_low) / seg_high

        range0 = range_pct(n - VCP_WINDOW_DAYS, n)                        # 최근 4주
        range1 = range_pct(n - VCP_WINDOW_DAYS * 2, n - VCP_WINDOW_DAYS)  # 직전 4주
        range2 = range_pct(n - VCP_WINDOW_DAYS * 3, n - VCP_WINDOW_DAYS * 2)  # 그 직전 4주

        if range0 is not None and range1 is not None and range2 is not None and range1 > 0 and range2 > 0:
            result.vcp_ratio = range0 / range1
            result.vcp_forming = (range0 <= range1 * VCP_CONTRACTION_THRESHOLD) and \
                                  (range1 <= range2 * VCP_CONTRACTION_THRESHOLD)

    # --- 피벗(베이스 내부 저항선) 근사치: 당일 제외 최근 10주 내 최고가 ---
    if n >= PIVOT_LOOKBACK_DAYS + 1:
        pivot = float(high.iloc[-(PIVOT_LOOKBACK_DAYS + 1):-1].max())
        if pivot > 0:
            result.pivot = pivot
            result.pivot_position = float(close.iloc[-1]) / pivot - 1.0
            result.pivot_near = PIVOT_NEAR_LOW <= result.pivot_position <= PIVOT_NEAR_HIGH


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _score_dryup(ratio: float) -> float:
    """낮을수록(거래량이 마를수록) 높은 점수. 0.5 이하=10점, 1.2 이상=0점."""
    lo, hi = 0.5, 1.2
    return 10.0 * _clamp01((hi - ratio) / (hi - lo))


def _score_vcp(ratio: float) -> float:
    """VCP수축비율이 낮을수록(더 수축했을수록) 높은 점수. 0.3 이하=10점, 1.0 이상=0점."""
    lo, hi = 0.3, 1.0
    return 10.0 * _clamp01((hi - ratio) / (hi - lo))


def _score_pivot(position: float) -> float:
    """피벗 대비 -5%~0% 구간이 10점(가장 좋음). 그 구간을 벗어날수록 점수가 줄어든다."""
    if PIVOT_NEAR_LOW <= position <= PIVOT_NEAR_HIGH:
        return 10.0
    if position > PIVOT_NEAR_HIGH:
        return 10.0 * _clamp01(1.0 - position / 0.10)  # +10% 이상이면 0점
    return 10.0 * _clamp01(1.0 - (PIVOT_NEAR_LOW - position) / 0.15)  # -20% 이하면 0점


def compute_setup_score(r: "StockResult") -> Optional[float]:
    """
    참고용 셋업 점수(0~10) = VCP30% + Pivot30% + Dryup20% + RS20%.
    8개 조건 판정과 무관하며 매수 신호가 아니다. 돌파거래량은 여기 포함하지
    않고 "돌파" 여부를 별도 플래그(compute_breakout_signal)로 판단한다.
    구성 지표 중 하나라도 계산이 안 된 종목은 (추정으로 채우지 않고) None으로 둔다.
    가중치는 초기값이며, 실거래 성과가 쌓이면 재조정할 예정이다.
    """
    if (r.dryup_ratio is None or r.vcp_ratio is None or
            r.pivot_position is None or r.rs_percentile is None):
        return None

    sub_scores = {
        "dryup": _score_dryup(r.dryup_ratio),
        "vcp": _score_vcp(r.vcp_ratio),
        "pivot": _score_pivot(r.pivot_position),
        "rs": r.rs_percentile / 10.0,
    }
    score = sum(sub_scores[k] * w for k, w in SETUP_SCORE_WEIGHTS.items())
    return round(score, 2)


def compute_breakout_signal(r: "StockResult") -> Optional[bool]:
    """'돌파': 피벗을 상향 돌파(피벗대비위치 > 0) + 거래량이 50일 평균의 1.5배 이상."""
    if r.pivot_position is None or r.breakout_vol_ratio is None:
        return None
    return r.pivot_position > 0 and r.breakout_vol_ratio >= BREAKOUT_VOL_RATIO_MIN


def compute_market_gate(index_close: pd.Series) -> Optional[str]:
    """
    A. 시장 게이팅: 지수 자체에 8개 조건과 같은 방식(SMA50/150/200)을 적용해
    우호적/중립/비우호적을 판정한다. 8개 조건 판정과는 무관한 참고 지표다.
      조건1: 지수종가 > SMA50
      조건2: SMA50 > SMA150 > SMA200 (정배열)
      조건3: 오늘 SMA200 > 20거래일 전 SMA200 (200일선 상승 중)
    3개 다 충족=우호적, 1~2개=중립, 0개=비우호적.
    """
    if len(index_close) < MIN_TRADING_DAYS:
        return None

    sma50 = index_close.rolling(50).mean()
    sma150 = index_close.rolling(150).mean()
    sma200 = index_close.rolling(200).mean()

    if pd.isna(sma200.iloc[-1]) or pd.isna(sma150.iloc[-1]) or pd.isna(sma50.iloc[-1]):
        return None
    if len(sma200) <= MA_TREND_LOOKBACK or pd.isna(sma200.iloc[-1 - MA_TREND_LOOKBACK]):
        return None

    last_close = float(index_close.iloc[-1])
    last_sma50, last_sma150, last_sma200 = float(sma50.iloc[-1]), float(sma150.iloc[-1]), float(sma200.iloc[-1])
    sma200_1m_ago = float(sma200.iloc[-1 - MA_TREND_LOOKBACK])

    conds = [
        last_close > last_sma50,
        last_sma50 > last_sma150 > last_sma200,
        last_sma200 > sma200_1m_ago,
    ]
    count = sum(conds)
    if count == 3:
        return MARKET_GATE_FAVORABLE
    if count == 0:
        return MARKET_GATE_UNFAVORABLE
    return MARKET_GATE_NEUTRAL


def apply_v2_trend_as_pass_all(results: list["StockResult"]) -> None:
    """
    '전체통과(8개AND)'와 '충족조건수'의 조건8을 레거시 RS(3/6/12개월 단순평균 백분위>=70)에서
    v2 RS(RS_Score>=80, sepa/config.py rs_min)로 바꾼다 -> 전체통과 == v2 TREND_OK.
    레거시 RS(조건8_RS랭킹70이상_대체지표, RS_백분위랭킹)는 비교용 참고 컬럼으로만 남긴다.

    v2를 평가할 수 없는 종목(KR 유동성 유니버스 밖, v2 개별 종목 평가 실패, 데이터 부족)은
    조건8을 판정할 수 없으므로 전체통과 False로 둔다(추정으로 채우지 않는다).
    v2 단계가 성공한 실행에서만 호출한다(실패/생략 시엔 레거시 판정이 그대로 남는다).
    """
    for r in results:
        if r.status != "OK":
            continue
        v2 = r.v2 or {}
        trend = v2.get("trend_ok") if r.in_universe else None
        r.pass_all = bool(trend) if trend is not None else False

        conds_1_7 = [
            r.cond1_above_150_200, r.cond2_150_above_200, r.cond3_200_rising,
            r.cond4_50_above_150_200, r.cond5_above_50, r.cond6_30pct_above_low,
            r.cond7_within_25pct_high,
        ]
        if any(c is None for c in conds_1_7):
            continue
        cond8_v2 = v2.get("cond8_v2") if r.in_universe else None
        r.met_count = sum(conds_1_7) + (1 if cond8_v2 is True else 0)


def entry_trigger(r: "StockResult") -> Optional[str]:
    """
    '진입 위치/트리거' 항목: 충족하면 근거 문자열, 아니면 None.
    (1) 피벗임박(피벗 -5%~0%) (2) 당일 돌파(피벗 위 + 거래량 1.5배) (3) v2가 '최근 N일 내
    확인된 돌파'로 본 종목이 아직 피벗 -5%~+5% 유효 구간에 있음(돌파 직후 눌림/안착).
    (3)은 v2 필드(recent_breakout_days_ago, pivot_distance_pct)를 읽으므로 v2 단계가
    끝난 뒤에 호출해야 하고, v2가 없으면 (1)(2)만 본다.
    """
    if r.pivot_near is True:
        return "피벗임박"
    if r.breakout_signal is True:
        return "당일돌파"
    v2 = r.v2 or {}
    days = v2.get("recent_breakout_days_ago")
    dist = v2.get("pivot_distance_pct")
    if (days is not None and dist is not None and days <= GO_RECENT_BREAKOUT_DAYS
            and GO_RECENT_BREAKOUT_DIST_MIN_PCT <= dist <= GO_RECENT_BREAKOUT_DIST_MAX_PCT):
        return f"최근돌파({int(days)}일전, 피벗{dist:+.1f}%)"
    return None


def compute_entry_checklist(r: "StockResult") -> tuple[Optional[int], Optional[str], Optional[str]]:
    """
    B. 종목별 진입 체크리스트: 8/8 통과 종목에만 계산한다(그 외에는 None, None, None).
    6개 항목 중 충족 개수로 GO(6)/WATCH(5)/NO-GO(4이하)를 판정하고, v2 진입상태가
    GO_BREAKOUT/GO_PULLBACK이면 (8/8 통과 종목 한정) 개수와 무관하게 GO로 승격한다.
    8개 조건 판정과는 무관한 참고 지표이며 매수 신호가 아니다. 반환: (개수, 판정, 근거).
    """
    if r.pass_all is not True:
        return None, None, None

    trigger = entry_trigger(r)
    checks = [
        r.market_gate_status == MARKET_GATE_FAVORABLE,
        trigger is not None,
        r.rs_percentile is not None and r.rs_percentile >= GO_RS_THRESHOLD,
        r.high52w_position is not None and r.high52w_position >= GO_HIGH52W_POSITION_MIN,
        r.dryup_ratio is not None and r.dryup_ratio <= GO_DRYUP_MAX,
        r.setup_score is not None and r.setup_score >= GO_SETUP_SCORE_MIN,
    ]
    count = sum(checks)
    if count >= GO_MIN_COUNT:
        verdict = ENTRY_VERDICT_GO
    elif count >= WATCH_MIN_COUNT:
        verdict = ENTRY_VERDICT_WATCH
    else:
        verdict = ENTRY_VERDICT_NOGO

    reason = f"트리거: {trigger}" if trigger else "트리거 없음(피벗임박/돌파/최근돌파 모두 아님)"
    if r.market_gate_status != MARKET_GATE_FAVORABLE:
        reason += f" | 시장게이트 {r.market_gate_status or '미확인'}"

    v2_state = (r.v2 or {}).get("entry_state")
    if v2_state in v2_states.GO_STATES:
        if verdict != ENTRY_VERDICT_GO:
            reason += f" | v2 {v2_state}로 GO 승격"
        else:
            reason += f" | v2 {v2_state}"
        verdict = ENTRY_VERDICT_GO
    return count, verdict, reason


# ----------------------------------------------------------------------------
# 대시보드 미니차트 데이터 (8/8 통과 종목 전용, 참고용 보조지표 포함)
# ----------------------------------------------------------------------------
def compute_rsi(close: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    """표준 RSI(Wilder 방식 지수평활). 종가만으로 계산되며 8개 조건 판정과 무관."""
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()

    rs = avg_gain / avg_loss
    rsi = 100 - (100 / (1 + rs))
    rsi = rsi.where(avg_loss != 0, 100.0)                              # 하락이 전혀 없으면 100
    rsi = rsi.where(~((avg_gain == 0) & (avg_loss == 0)), 50.0)        # 변동이 전혀 없으면 중립 50
    return rsi


def _series_tail_list(series: pd.Series, digits: Optional[int] = None) -> list:
    tail = series.iloc[-CHART_TRADING_DAYS:]
    if digits is None:
        return [None if pd.isna(v) else int(v) for v in tail]
    return [None if pd.isna(v) else round(float(v), digits) for v in tail]


def build_chart_data(pass_rows: list[tuple[str, str]], start_date: str) -> dict[str, dict]:
    """
    8/8 통과 종목만 대상으로, 대시보드 미니차트에 쓸 최근 1년치 종가/고저가/
    이동평균/거래량/RSI를 뽑는다. 이미 스크리닝 단계에서 조회한 데이터를 재사용하지
    않고 해당 종목들만 다시 조회한다 (통과 종목 수가 적어 비용이 크지 않음).
    개별 종목이 실패해도 나머지 차트 생성에는 영향 없다.

    high/low 는 대시보드 미니차트에서 스윙 고점·저점(변곡점)과 가격대별 거래량
    (매물대)을 그리는 데 쓴다. 8개 조건 판정과는 무관한 참고용 차트 데이터다.
    """
    charts: dict[str, dict] = {}
    for code, name in pass_rows:
        try:
            df = fetch_price_history(code, start_date)
            df = df.sort_index()
            df = df[~df.index.duplicated(keep="last")]
            df = df.dropna(subset=["Close", "High", "Low"])
            if "Volume" not in df.columns or len(df) < 60:
                continue

            close = df["Close"].astype(float)
            high = df["High"].astype(float)
            low = df["Low"].astype(float)
            volume = df["Volume"].astype(float)
            sma50 = close.rolling(50).mean()
            sma150 = close.rolling(150).mean()
            sma200 = close.rolling(200).mean()
            rsi = compute_rsi(close)

            charts[code] = {
                "dates": [d.strftime("%Y-%m-%d") for d in close.index[-CHART_TRADING_DAYS:]],
                "close": _series_tail_list(close, 2),
                "high": _series_tail_list(high, 2),
                "low": _series_tail_list(low, 2),
                "sma50": _series_tail_list(sma50, 2),
                "sma150": _series_tail_list(sma150, 2),
                "sma200": _series_tail_list(sma200, 2),
                "volume": _series_tail_list(volume),
                "rsi": _series_tail_list(rsi, 1),
            }
        except Exception as exc:  # noqa: BLE001 - 종목 하나 실패가 전체를 죽이면 안 됨
            logger.warning("[%s %s] 차트 데이터 생성 실패: %s", code, name, exc)
    return charts


# ----------------------------------------------------------------------------
# RS(대체 지표) 계산
# ----------------------------------------------------------------------------
def compute_excess_returns(stock_close: pd.Series, index_close: pd.Series) -> dict[str, Optional[float]]:
    """종가 시계열로부터 3/6/12개월 초과수익률(종목 - 지수)을 계산."""
    last_date = stock_close.index[-1]
    last_price = float(stock_close.iloc[-1])
    out: dict[str, Optional[float]] = {}

    for label, days in RS_PERIODS_DAYS.items():
        target_date = last_date - pd.Timedelta(days=days)
        past_stock_price = asof_price(stock_close, target_date)
        past_index_price = asof_price(index_close, target_date)

        if not past_stock_price or not past_index_price:
            out[label] = None
            continue

        stock_ret = (last_price / past_stock_price) - 1.0
        index_ret = (float(index_close.asof(last_date)) / past_index_price) - 1.0
        out[label] = stock_ret - index_ret

    return out


# ----------------------------------------------------------------------------
# 메인 스크리닝 로직
# ----------------------------------------------------------------------------
def run_screening(market_key: str, top_n: int, max_workers: int, limit: Optional[int] = None,
                  cfg=None, skip_v2: bool = False) -> pd.DataFrame:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    cfg = cfg or SEPA_CFG

    if market_key == "KR":
        listing = fetch_stock_listing("KRX")
        listing = enrich_kr_listing_market_data(listing)
        universe = v2_universe.select_kr_candidates(listing, cfg.universe)
        benchmark_codes = (("KOSPI", KOSPI_INDEX_CODE), ("KOSDAQ", KOSDAQ_INDEX_CODE))
        logger.info("KR 유니버스 확정: %d종목 (모드=%s)", len(universe), cfg.universe.kr_mode)

        # 기본 유니버스가 비었는데 AI 관찰목록만 추가되어 정상 결과처럼 저장되는
        # 사고를 막는다. 이 검사는 AI 확장보다 먼저 실행해야 한다.
        target_n = (cfg.universe.kr_liquidity_candidate_n
                    if cfg.universe.kr_mode == "liquidity"
                    else cfg.universe.kr_market_cap_top_n)
        minimum_safe_n = min(100, target_n)
        if len(universe) < minimum_safe_n:
            raise RuntimeError(
                f"KR 기본 유니버스 비정상: {len(universe)}종목 "
                f"(최소 안전기준 {minimum_safe_n}). 결과 저장을 중단합니다."
            )
    elif market_key == "US":
        universe = get_universe_us()
        benchmark_codes = (("US", US_INDEX_CODE),)
    else:
        raise ValueError(f"알 수 없는 시장 키: {market_key}")

    # S&P500/기본 KR 후보군 밖의 AI 핵심 종목도 75종목 트래커에서 빠지지 않게 합친다.
    try:
        universe = extend_screening_universe(universe, market_key)
    except Exception as exc:  # noqa: BLE001 - 설정 탭 문제로 기존 스크리닝까지 중단하지 않도록
        logger.warning("AI 전용 유니버스 확장 실패 (기존 유니버스로 계속): %s", exc)

    if limit:
        universe = universe.head(limit)
        logger.info("개발/테스트 모드: 상위 %d종목으로 제한", limit)

    start_date = (pd.Timestamp.today() - pd.Timedelta(days=HISTORY_CALENDAR_DAYS)).strftime("%Y-%m-%d")

    logger.info("벤치마크 지수(%s) 조회 중...", ", ".join(label for label, _ in benchmark_codes))
    index_close: dict[str, pd.Series] = {}
    for label, code in benchmark_codes:
        idx_df = fetch_price_history(code, start_date, market=label)
        idx_df = idx_df.sort_index()
        idx_df = idx_df[~idx_df.index.duplicated(keep="last")]
        idx_df = idx_df.dropna(subset=["Close"])  # 데이터 소스가 드물게 특정일을 통째로 NaN 반환하는 문제 방지
        index_close[label] = idx_df["Close"].astype(float)

    # --- A. 시장 게이팅: 지수별로 한 번씩만 계산 ---
    market_gates: dict[str, Optional[str]] = {
        label: compute_market_gate(series) for label, series in index_close.items()
    }
    for label, status in market_gates.items():
        logger.info("시장 게이팅[%s]: %s", label, status or "판정불가")

    results: list[StockResult] = []
    ohlcv_map: dict[str, pd.DataFrame] = {}
    market_map: dict[str, str] = {}

    logger.info("종목별 가격 데이터 조회 및 조건 1~7 판정 시작 (동시성 %d)...", max_workers)
    total = len(universe)
    done_count = 0
    failed_codes: list[str] = []

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(
                evaluate_stock, row.Code, row.Name, row.Market, row.Marcap, start_date
            ): row
            for row in universe.itertuples(index=False)
        }
        for future in as_completed(futures):
            row = futures[future]
            done_count += 1
            try:
                stock_result, ohlcv = future.result()
            except Exception as exc:  # noqa: BLE001 - 개별 종목 실패가 전체를 죽이지 않도록
                logger.error("[%s %s] 예기치 못한 오류: %s", row.Code, row.Name, exc)
                stock_result = StockResult(
                    code=row.Code, name=row.Name, market=row.Market, marcap=row.Marcap,
                    status="확인불가", exclude_reason=f"예외 발생: {exc}",
                )
                ohlcv = None

            if ohlcv is not None:
                ohlcv_map[stock_result.code] = ohlcv          # 확인불가여도 유동성 랭킹엔 쓸 수 있음
            if stock_result.status == "확인불가":
                failed_codes.append(f"{stock_result.code} {stock_result.name}: {stock_result.exclude_reason}")
            else:
                market_map[stock_result.code] = stock_result.market

            results.append(stock_result)
            if done_count % 25 == 0 or done_count == total:
                logger.info("진행률: %d/%d", done_count, total)

    if failed_codes:
        logger.warning("데이터 조회/계산 실패 또는 확인불가 종목 %d건:", len(failed_codes))
        for line in failed_codes:
            logger.warning("  - %s", line)

    # A stock and its benchmark must describe the same closed session before
    # computing cross-sectional RS, market breadth or actionable v2 signals.
    for r in results:
        if r.status != "OK":
            continue
        prices = ohlcv_map.get(r.code)
        benchmark = index_close.get(r.market)
        stock_day = _last_price_date(prices) if prices is not None else None
        benchmark_day = pd.Timestamp(benchmark.index.max()).tz_localize(None).normalize() if benchmark is not None else None
        if stock_day != benchmark_day or stock_day is None:
            r.status = "확인불가"
            r.exclude_reason = f"시세 기준일 불일치 (종목 {stock_day}, 지수 {benchmark_day})"

    # --- 레거시 RS(대체 지표) 계산: OK 상태인 종목만 대상 ---
    logger.info("레거시 상대강도(RS, 3/6/12개월 달력일) 계산 중...")
    for r in results:
        if r.status != "OK":
            continue
        _ohlcv = ohlcv_map.get(r.code)
        stock_close = _ohlcv["Close"].astype(float) if _ohlcv is not None else None
        if stock_close is None:
            continue
        bench = index_close.get(r.market)
        if bench is None:
            r.status = "확인불가"
            r.exclude_reason = f"벤치마크 지수 없음 (market={r.market})"
            continue

        excess = compute_excess_returns(stock_close, bench)
        if any(v is None for v in excess.values()):
            r.status = "확인불가"
            r.exclude_reason = "RS(3/6/12개월 초과수익률) 계산 불가 - 데이터 이력 부족"
            continue

        r.rs_3m, r.rs_6m, r.rs_12m = excess["3m"], excess["6m"], excess["12m"]
        # 동일가중 평균. (IBD RS처럼 최근 구간에 가중치를 더 주는 방식이 아니라
        # 3/6/12개월을 단순 평균한 값이며, 이는 설계상 임의 선택임을 명시)
        r.rs_raw = float(np.mean([r.rs_3m, r.rs_6m, r.rs_12m]))
        r.rs_momentum_diff = r.rs_3m - r.rs_12m
        r.rs_rising = r.rs_3m > r.rs_6m > r.rs_12m

    # --- RS 백분위 랭킹 (유니버스 내에서, OK 상태 + rs_raw 유효한 종목 대상) ---
    valid_rs = [r for r in results if r.status == "OK" and r.rs_raw is not None]
    if valid_rs:
        rs_values = pd.Series([r.rs_raw for r in valid_rs])
        pct_ranks = rs_values.rank(pct=True) * 100.0
        for r, pct in zip(valid_rs, pct_ranks):
            r.rs_percentile = float(pct)
            r.cond8_rs_rank = r.rs_percentile >= RS_RANK_THRESHOLD

    # --- 최종 판정: 8개 조건 전부 충족 ---
    for r in results:
        if r.status != "OK":
            r.pass_all = False
            continue
        conds = [
            r.cond1_above_150_200, r.cond2_150_above_200, r.cond3_200_rising,
            r.cond4_50_above_150_200, r.cond5_above_50, r.cond6_30pct_above_low,
            r.cond7_within_25pct_high, r.cond8_rs_rank,
        ]
        if any(c is None for c in conds):
            r.status = "확인불가"
            r.exclude_reason = r.exclude_reason or "조건 판정 불완전"
            r.pass_all = False
        else:
            r.met_count = sum(conds)
            r.pass_all = all(conds)

    # --- 셋업 점수 / 돌파 / 시장게이팅 (참고용, 전체 스크리닝 대상 종목에 계산) ---
    for r in results:
        if r.status == "OK":
            r.setup_score = compute_setup_score(r)
            r.breakout_signal = compute_breakout_signal(r)
            r.market_gate_status = market_gates.get(r.market)

    # ========================================================================
    # SEPA Screener v2 단계 (유니버스 확정 → RS v2 → SETUP/ENTRY/EXIT → 시장국면)
    # ========================================================================
    v2_ok = False
    if not skip_v2:
        try:
            _run_v2_stage(market_key, results, ohlcv_map, index_close, cfg)
            v2_ok = True
        except Exception as exc:  # noqa: BLE001 - v2 실패가 레거시 결과를 죽이지 않도록
            logger.error("v2 단계 실패 (레거시 결과는 정상): %s", exc, exc_info=True)
    else:
        logger.info("--skip-v2: v2 단계 생략")

    # --- 전체통과(8개AND)의 조건8을 v2 RS(RS_Score>=80)로 통일 ---
    if v2_ok:
        apply_v2_trend_as_pass_all(results)
    else:
        logger.warning("v2 RS를 쓸 수 없어 이번 실행의 '전체통과'는 레거시 RS(백분위>=%d) 기준입니다 "
                       "(v2 TREND_OK와 일치하지 않을 수 있음)", RS_RANK_THRESHOLD)

    # --- B. 종목별 진입 체크리스트 (레거시. 8/8 통과 종목에만) ---
    # v2 결과(최근 돌파 이력, GO 상태)를 읽으므로 v2 단계 뒤에 계산한다. v2가 실패/생략돼도
    # r.v2가 비어 있을 뿐 (피벗임박/당일돌파 기반) 판정은 그대로 나온다.
    for r in results:
        r.entry_checklist_count, r.entry_verdict, r.entry_verdict_reason = compute_entry_checklist(r)

    frame = results_to_dataframe(results)
    if os.getenv("SEPA_RESEARCH_EXPORT") == "1":
        from research_tracker import export_inputs
        export_inputs(frame, ohlcv_map, index_close, cfg, market_key)
    return frame


def _benchmark_for(market_seg: str, index_close: dict[str, pd.Series]) -> Optional[pd.Series]:
    """종목의 소속시장(KOSPI/KOSDAQ/US) → 벤치마크 지수 종가."""
    if market_seg in index_close:
        return index_close[market_seg]
    if "US" in index_close:
        return index_close["US"]
    return next(iter(index_close.values()), None)


def _run_v2_stage(market_key: str, results: list[StockResult],
                  ohlcv_map: dict[str, pd.DataFrame],
                  index_close: dict[str, pd.Series], cfg) -> None:
    ok = [r for r in results if r.status == "OK" and r.code in ohlcv_map]

    # --- 유니버스 확정 (KR liquidity 모드: 20일 평균 거래대금 상위 N) ---
    if market_key == "KR" and cfg.universe.kr_mode == "liquidity":
        atv = {r.code: r.avg_trading_value_20 for r in results if r.code in ohlcv_map}
        keep = v2_universe.finalize_liquidity_universe(atv, cfg.universe)
        for r in results:
            r.in_universe = (r.code in keep) if r.code in ohlcv_map else False
    else:
        for r in results:
            r.in_universe = True

    # --- RS v2: 유니버스(in_universe) + OK 종목만 percentile 모수 ---
    rs_codes = [r.code for r in ok if r.in_universe]
    rs_ohlcv = {c: ohlcv_map[c] for c in rs_codes}
    bench_by_code = {}
    for r in ok:
        if r.in_universe:
            bench_by_code[r.code] = _benchmark_for(r.market, index_close)
    logger.info("RS v2 계산 중... (모수 %d종목)", len(rs_codes))
    rs_v2_map = compute_rs_v2(rs_ohlcv, bench_by_code, cfg.rs) if rs_codes else {}

    # --- 종목별 SETUP / ENTRY / EXIT (유니버스 포함 종목만) ---
    logger.info("v2 SETUP/ENTRY/EXIT 판정 중...")
    for r in ok:
        if not r.in_universe:
            continue
        rs = rs_v2_map.get(r.code)
        cond_1_7 = [
            r.cond1_above_150_200, r.cond2_150_above_200, r.cond3_200_rising,
            r.cond4_50_above_150_200, r.cond5_above_50, r.cond6_30pct_above_low,
            r.cond7_within_25pct_high,
        ]
        try:
            r.v2 = evaluate_stock_v2(
                ohlcv_map[r.code], cfg,
                cond_1_7=cond_1_7, close_today=r.close, high_52w=r.high_52w, rs=rs,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[%s %s] v2 종목 판정 실패: %s", r.code, r.name, exc)
            r.v2 = {}

    # --- 시장 국면 (지수별) + breadth ---
    segments = sorted({r.market for r in ok})
    for seg in segments:
        idx = _benchmark_for(seg, index_close)
        seg_flags = [
            (r.close > r.sma50) if (r.close is not None and r.sma50 is not None) else None
            for r in ok if r.market == seg and r.in_universe
        ]
        breadth = v2_regime.breadth_ratio_from_flags(seg_flags)
        reg = v2_regime.market_regime(idx, cfg.regime, breadth) if idx is not None else None
        for r in ok:
            if r.market != seg or not r.in_universe:
                continue
            if reg is not None:
                r.v2["market_regime"] = reg.regime
                r.v2["breadth_50"] = reg.breadth_50
                r.v2["entry_size_factor"] = reg.entry_size_factor
        if reg is not None:
            logger.info("시장국면[%s]: %s (breadth50=%.2f, 권장진입비중=%.2f)",
                        seg, reg.regime, reg.breadth_50 or 0.0, reg.entry_size_factor or 0.0)

    n_trend = sum(1 for r in ok if r.v2.get("trend_ok") is True)
    n_go = sum(1 for r in ok if r.v2.get("entry_state") in v2_states.GO_STATES)
    logger.info("v2 결과: TREND_OK %d, GO(BREAKOUT+PULLBACK) %d / OK %d종목", n_trend, n_go, len(ok))


def _csv_cell(v):
    """리스트 등 CSV/시트에 못 넣는 값을 문자열로 평탄화."""
    if isinstance(v, (list, tuple)):
        return " | ".join(str(x) for x in v)
    return v


def results_to_dataframe(results: list[StockResult]) -> pd.DataFrame:
    rows = []
    for r in results:
        row = {
            "종목코드": r.code,
            "종목명": r.name,
            "시장": r.market,
            "시가총액": r.marcap,
            "상태": r.status,
            "제외사유": r.exclude_reason,
            "종가": r.close,
            "등락률": r.change_pct,
            "SMA50": r.sma50,
            "SMA150": r.sma150,
            "SMA200": r.sma200,
            "52주최고가": r.high_52w,
            "52주최저가": r.low_52w,
            "52주고점대비_참고용": r.high52w_position,
            "조건1_150200위": r.cond1_above_150_200,
            "조건2_150위200": r.cond2_150_above_200,
            "조건3_200상승중": r.cond3_200_rising,
            "조건4_50위150200": r.cond4_50_above_150_200,
            "조건5_종가위50": r.cond5_above_50,
            "조건6_저가대비30pct이상": r.cond6_30pct_above_low,
            "조건7_고가대비25pct이내": r.cond7_within_25pct_high,
            "RS_3개월초과수익률": r.rs_3m,
            "RS_6개월초과수익률": r.rs_6m,
            "RS_12개월초과수익률": r.rs_12m,
            "RS_원점수": r.rs_raw,
            "RS_백분위랭킹": r.rs_percentile,
            "조건8_RS랭킹70이상_대체지표": r.cond8_rs_rank,
            "RS_3개월-12개월차_참고용": r.rs_momentum_diff,
            "RS상승중_참고용": r.rs_rising,
            "충족조건수(8개중, 참고용)": r.met_count,
            "전체통과(8개AND)": r.pass_all,
            "거래량": r.volume,
            "SMA50거래량": r.vol_sma50,
            "Dryup비율_참고용": r.dryup_ratio,
            "돌파거래량배율_참고용": r.breakout_vol_ratio,
            "VCP수축비율_근사치": r.vcp_ratio,
            "VCP형성중_근사치": r.vcp_forming,
            "피벗": r.pivot,
            "피벗대비위치_참고용": r.pivot_position,
            "피벗임박_참고용": r.pivot_near,
            "셋업점수_참고용_매수신호아님": r.setup_score,
            "돌파_참고용_매수신호아님": r.breakout_signal,
            "시장게이팅_참고용": r.market_gate_status,
            "진입체크리스트_충족수_참고용": r.entry_checklist_count,
            "진입판정_참고용_매수신호아님": r.entry_verdict,
            "진입판정사유_참고용": r.entry_verdict_reason,
            # --- v2 ---
            "20일평균거래대금": r.avg_trading_value_20,
            "유니버스포함": r.in_universe,
        }
        for k, kcol in V2_COLUMN_MAP.items():
            row[kcol] = _csv_cell(r.v2.get(k))
        rows.append(row)

    df = pd.DataFrame(rows)

    # 정렬: 레거시 통과 → v2 TREND_OK → EntryState 매력도 → SetupQuality → RS Score
    df["_es_rank"] = df["EntryState"].map(v2_states.ENTRY_STATE_RANK).fillna(99)
    df = df.sort_values(
        ["전체통과(8개AND)", "TREND_OK_v2", "_es_rank",
         "SetupQuality점수", "RS_Score", "셋업점수_참고용_매수신호아님", "RS_백분위랭킹"],
        ascending=[False, False, True, False, False, False, False], na_position="last",
    ).drop(columns=["_es_rank"])
    return df.reset_index(drop=True)


# ----------------------------------------------------------------------------
# 구글시트 업로드 (연동 정보 없으면 조용히 건너뜀)
# ----------------------------------------------------------------------------
def _apply_sheet_formatting(ws, df: pd.DataFrame) -> None:
    """가독성을 위한 서식: 헤더 고정/굵게, 기본 필터, 전체통과 행 하이라이트."""
    import gspread.utils as gutils

    n_rows, n_cols = len(df), len(df.columns)
    last_col = gutils.rowcol_to_a1(1, n_cols).rstrip("1")  # 예: 3 -> "C"
    header_row = 2  # 1행: 안내문구, 2행: 실제 헤더
    first_data_row = header_row + 1
    last_data_row = header_row + n_rows

    pass_col_idx = list(df.columns).index("전체통과(8개AND)") + 1
    pass_col_letter = gutils.rowcol_to_a1(1, pass_col_idx).rstrip("1")

    ws.freeze(rows=header_row)
    ws.format(f"A{header_row}:{last_col}{header_row}", {
        "textFormat": {"bold": True},
        "backgroundColor": {"red": 0.90, "green": 0.90, "blue": 0.90},
    })
    ws.set_basic_filter(f"A{header_row}:{last_col}{last_data_row}")

    if n_rows > 0:
        rule = {
            "requests": [{
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [{
                            "sheetId": ws.id,
                            "startRowIndex": first_data_row - 1,
                            "endRowIndex": last_data_row,
                            "startColumnIndex": 0,
                            "endColumnIndex": n_cols,
                        }],
                        "booleanRule": {
                            "condition": {
                                "type": "CUSTOM_FORMULA",
                                "values": [{"userEnteredValue": f"=${pass_col_letter}{first_data_row}=TRUE"}],
                            },
                            "format": {"backgroundColor": {"red": 0.80, "green": 0.94, "blue": 0.80}},
                        },
                    },
                    "index": 0,
                },
            }],
        }
        ws.spreadsheet.batch_update(rule)


SUMMARY_HEADER = [
    "날짜", "스크리닝종목수", "정상판정", "확인불가", "8개조건전부통과",
    "평균RS백분위_정상판정종목", "평균충족조건수_정상판정종목",
]


def _upsert_daily_summary(sh, df: pd.DataFrame, run_date: str, cfg: MarketConfig) -> None:
    """누적 요약 탭에 오늘 자 요약 한 줄을 추가/갱신하고, 추세 차트를 붙여둔다."""
    import gspread

    summary_sheet_name = cfg.summary_sheet_name
    ok_df = df[df["상태"] == "OK"]
    row = [
        run_date,
        int(len(df)),
        int(len(ok_df)),
        int((df["상태"] == "확인불가").sum()),
        int((df["전체통과(8개AND)"] == True).sum()),  # noqa: E712
        round(float(ok_df["RS_백분위랭킹"].mean()), 2) if len(ok_df) else "",
        round(float(ok_df["충족조건수(8개중, 참고용)"].mean()), 2) if len(ok_df) else "",
    ]

    try:
        ws = sh.worksheet(summary_sheet_name)
        is_new = False
    except gspread.exceptions.WorksheetNotFound:
        ws = sh.add_worksheet(title=summary_sheet_name, rows="3000", cols=str(len(SUMMARY_HEADER) + 2))
        ws.update([SUMMARY_HEADER], "A1")
        ws.freeze(rows=1)
        ws.format(f"A1:{chr(ord('A') + len(SUMMARY_HEADER) - 1)}1", {"textFormat": {"bold": True}})
        is_new = True

    existing_dates = ws.col_values(1)  # 1행은 헤더
    if run_date in existing_dates:
        row_idx = existing_dates.index(run_date) + 1
        ws.update([row], f"A{row_idx}")
        logger.info("'%s' 탭의 %s 요약 행을 갱신했습니다.", summary_sheet_name, run_date)
    else:
        ws.append_row(row, value_input_option="USER_ENTERED")
        logger.info("'%s' 탭에 %s 요약 행을 추가했습니다.", summary_sheet_name, run_date)

    if is_new:
        _add_summary_chart(sh, ws, cfg)


def _add_summary_chart(sh, ws, cfg: MarketConfig) -> None:
    """누적 요약 탭에 '8개조건전부통과' 추이를 보여주는 꺾은선 차트를 한 번만 추가한다."""
    max_rows = int(ws.row_count)
    request = {
        "requests": [{
            "addChart": {
                "chart": {
                    "spec": {
                        "title": f"[{cfg.label}] 일별 8개 조건 전부 통과 종목 수 추이",
                        "basicChart": {
                            "chartType": "LINE",
                            "legendPosition": "BOTTOM_LEGEND",
                            "axis": [
                                {"position": "BOTTOM_AXIS", "title": "날짜"},
                                {"position": "LEFT_AXIS", "title": "통과 종목 수"},
                            ],
                            "domains": [{
                                "domain": {"sourceRange": {"sources": [{
                                    "sheetId": ws.id, "startRowIndex": 0, "endRowIndex": max_rows,
                                    "startColumnIndex": 0, "endColumnIndex": 1,
                                }]}},
                            }],
                            "series": [{
                                "series": {"sourceRange": {"sources": [{
                                    "sheetId": ws.id, "startRowIndex": 0, "endRowIndex": max_rows,
                                    "startColumnIndex": 4, "endColumnIndex": 5,
                                }]}},
                                "targetAxis": "LEFT_AXIS",
                            }],
                            "headerCount": 1,
                        },
                    },
                    "position": {
                        "overlayPosition": {
                            "anchorCell": {"sheetId": ws.id, "rowIndex": 0, "columnIndex": len(SUMMARY_HEADER) + 1},
                        },
                    },
                },
            },
        }],
    }
    sh.batch_update(request)


STOCK_HISTORY_HEADER = [
    "날짜", "종목코드", "종목명",
    "조건1", "조건2", "조건3", "조건4", "조건5", "조건6", "조건7", "조건8",
    "전체통과", "RS백분위", "RS상승중", "52주고점대비",
    "VCP수축비율", "Dryup비율", "피벗대비위치", "셋업점수", "돌파",
    "시장게이팅", "진입체크리스트충족수", "진입판정",
    # v2
    "TREND_OK_v2", "RS_Score", "RS_20D_Change", "SetupQuality", "SETUP_READY",
    "피벗거리_pct", "EntryState", "ExitState", "시장국면_v2",
]


def _clean_cell(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if isinstance(v, (np.floating, np.integer)):
        return float(v)
    return v


def _append_daily_stock_history(sh, df: pd.DataFrame, run_date: str, cfg: MarketConfig) -> None:
    """'일별종목이력' 탭에 오늘자 종목별(정상판정만) 결과를 한 줄씩 쌓는다.
    다음날/과거와 비교할 수 있도록 날짜별로 계속 누적되며, 같은 날 재실행 시
    그날 행만 다시 만들어 덮어쓴다(중복 방지)."""
    import gspread

    sheet_name = f"{cfg.sheet_tab_prefix}일별종목이력"
    ok_df = df[df["상태"] == "OK"]

    col_map = [
        "종목코드", "종목명",
        "조건1_150200위", "조건2_150위200", "조건3_200상승중", "조건4_50위150200",
        "조건5_종가위50", "조건6_저가대비30pct이상", "조건7_고가대비25pct이내", "조건8_RS랭킹70이상_대체지표",
        "전체통과(8개AND)", "RS_백분위랭킹", "RS상승중_참고용", "52주고점대비_참고용",
        "VCP수축비율_근사치", "Dryup비율_참고용", "피벗대비위치_참고용",
        "셋업점수_참고용_매수신호아님", "돌파_참고용_매수신호아님",
        "시장게이팅_참고용", "진입체크리스트_충족수_참고용", "진입판정_참고용_매수신호아님",
        "TREND_OK_v2", "RS_Score", "RS_20D_Change", "SetupQuality점수", "SETUP_READY",
        "피벗거리_pct", "EntryState", "ExitState", "시장국면_v2",
    ]
    new_rows = [[run_date] + [_clean_cell(v) for v in row] for row in ok_df[col_map].itertuples(index=False)]

    try:
        ws = sh.worksheet(sheet_name)
        existing = ws.get_all_values()
        old_rows = [row for row in existing[1:] if row and row[0] != run_date]  # 오늘자 재실행 시 중복 제거
    except gspread.exceptions.WorksheetNotFound:
        ws = sh.add_worksheet(title=sheet_name, rows="1000", cols=str(len(STOCK_HISTORY_HEADER) + 2))
        old_rows = []

    all_values = [STOCK_HISTORY_HEADER] + old_rows + new_rows
    ws.resize(rows=max(len(all_values) + 10, 100), cols=len(STOCK_HISTORY_HEADER) + 2)
    ws.update(all_values, "A1")
    ws.freeze(rows=1)
    ws.format(f"A1:{chr(ord('A') + len(STOCK_HISTORY_HEADER) - 1)}1", {"textFormat": {"bold": True}})

    logger.info("'%s' 탭에 %s 종목별 이력 %d행 반영 완료 (누적 %d행).",
                sheet_name, run_date, len(new_rows), len(all_values) - 1)


def upload_to_google_sheets(df: pd.DataFrame, run_date: str, cfg: MarketConfig) -> bool:
    creds_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
    sheet_id = os.environ.get("GOOGLE_SHEET_ID")

    if not creds_json or not sheet_id:
        logger.info("GOOGLE_SERVICE_ACCOUNT_JSON 또는 GOOGLE_SHEET_ID 환경변수가 없어 "
                     "구글시트 업로드를 생략합니다. (CSV 저장만 수행)")
        return False

    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError:
        logger.warning("gspread/google-auth가 설치되어 있지 않아 구글시트 업로드를 건너뜁니다.")
        return False

    try:
        # Windows/PowerShell에서 Secret 값에 UTF-8 BOM이 섞여 들어오는 경우 방어
        creds_dict = json.loads(creds_json.lstrip("﻿"))
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        credentials = Credentials.from_service_account_info(creds_dict, scopes=scopes)
        gc = gspread.authorize(credentials)
        sh = gc.open_by_key(sheet_id)

        sheet_name = f"{cfg.sheet_tab_prefix}{run_date}"  # 예: 2026-08-16 / US_2026-08-16
        try:
            ws = sh.worksheet(sheet_name)
            sh.del_worksheet(ws)  # 같은 날 재실행 시 덮어쓰기
            logger.info("기존 '%s' 탭을 삭제하고 새로 생성합니다.", sheet_name)
        except gspread.exceptions.WorksheetNotFound:
            pass

        ws = sh.add_worksheet(title=sheet_name, rows=str(len(df) + 10), cols=str(len(df.columns) + 2))

        header = [f"※ [{cfg.label}] 8번 RS는 IBD RS가 없어 대체 지표로 계산합니다: '전체통과'의 8번 조건은 v2 RS_Score≥80"
                   f"(21·63·126·252거래일 초과수익 percentile 가중합)이며 v2 TREND_OK와 같습니다. "
                   f"'조건8'·'RS백분위'는 {cfg.rs_note}(레거시 ≥70)로 계산한 비교용 참고 값입니다. "
                   "'충족조건수'는 참고용이며, '전체통과'만 8개 조건 전부 충족(AND) 여부의 공식 판정입니다. "
                   "'RS상승중'은 RS_3개월>RS_6개월>RS_12개월 여부입니다. "
                   "VCP/피벗/셋업점수/돌파/시장게이팅/진입판정은 8개 조건 판정과 무관한 진입 타이밍 참고 지표이며, "
                   "VCP는 실제 미너비니 방법론(스윙 고점/저점 기반 다중 파동 탐지)이 아닌 "
                   "고정 4주 구간 비교 근사치입니다. '진입판정(GO/WATCH/NO-GO)'은 8/8 통과 종목에만 계산되며 "
                   "6개 항목(시장게이트·진입위치/트리거·RS≥85·52주고점·Dry-up≤0.7·셋업점수≥7) 중 6=GO, 5=WATCH입니다. "
                   "진입위치/트리거는 피벗임박·당일돌파·최근3일내 돌파 후 유효구간 중 하나이고, "
                   "v2가 GO_BREAKOUT/GO_PULLBACK이면 GO로 승격합니다. 임계치는 초기값으로 추후 조정 예정입니다. "
                   "이 지표들은 전부 매수 신호가 아닙니다."]
        values = [header, list(df.columns)] + df.astype(object).where(pd.notnull(df), "").values.tolist()

        ws.update(values, "A1")
        _apply_sheet_formatting(ws, df)
        logger.info("구글시트 업로드 완료: 탭 '%s' (%d행)", sheet_name, len(df))

        try:
            _upsert_daily_summary(sh, df, run_date, cfg)
        except Exception as exc:  # noqa: BLE001 - 요약 탭 실패가 본 업로드 성공을 덮지 않도록
            logger.warning("'%s' 요약 탭 갱신 실패 (본 결과 업로드는 정상 완료됨): %s", cfg.summary_sheet_name, exc)

        try:
            _append_daily_stock_history(sh, df, run_date, cfg)
        except Exception as exc:  # noqa: BLE001 - 이력 탭 실패가 본 업로드 성공을 덮지 않도록
            logger.warning("'%s일별종목이력' 탭 갱신 실패 (본 결과 업로드는 정상 완료됨): %s", cfg.sheet_tab_prefix, exc)

        try:
            update_ai_tracker_sheets(sh, df, run_date, cfg.key)
        except Exception as exc:  # noqa: BLE001 - AI 탭 실패가 기존 스크리너 업로드를 막지 않도록
            logger.warning("AI 밸류체인 트래커 갱신 실패 (기존 결과 업로드는 정상 완료됨): %s", exc, exc_info=True)

        return True
    except Exception as exc:  # noqa: BLE001
        logger.error("구글시트 업로드 실패: %s", exc)
        return False


# ----------------------------------------------------------------------------
# 엔트리포인트
# ----------------------------------------------------------------------------
def run_market(market_key: str, run_date: str, args) -> None:
    cfg = MARKET_CONFIGS[market_key]
    t0 = time.time()
    logger.info("--- [%s] 스크리닝 시작 ---", cfg.label)

    sepa_cfg = SEPA_CFG
    overrides: dict = {}
    if args.universe_mode:
        overrides["universe.kr_mode"] = args.universe_mode
    if args.top_n != TOP_N_DEFAULT:
        overrides["universe.kr_market_cap_top_n"] = args.top_n
    if overrides:
        sepa_cfg = SEPA_CFG.with_overrides(overrides)

    df = run_screening(market_key=market_key, top_n=args.top_n, max_workers=args.workers,
                       limit=args.limit, cfg=sepa_cfg, skip_v2=args.skip_v2)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    full_path = OUTPUT_DIR / f"sepa_screening_{cfg.file_prefix}_full_{run_date}.csv"
    pass_path = OUTPUT_DIR / f"sepa_screening_{cfg.file_prefix}_pass_{run_date}.csv"
    latest_full_path = OUTPUT_DIR / f"latest_{cfg.file_prefix}_full.csv"
    latest_pass_path = OUTPUT_DIR / f"latest_{cfg.file_prefix}_pass.csv"

    df.to_csv(full_path, index=False, encoding="utf-8-sig")
    df.to_csv(latest_full_path, index=False, encoding="utf-8-sig")

    pass_df = df[df["전체통과(8개AND)"] == True]  # noqa: E712
    pass_df.to_csv(pass_path, index=False, encoding="utf-8-sig")
    pass_df.to_csv(latest_pass_path, index=False, encoding="utf-8-sig")

    logger.info("CSV 저장 완료: %s (전체 %d행), %s (통과 %d행)", full_path, len(df), pass_path, len(pass_df))

    chart_start_date = (pd.Timestamp.today() - pd.Timedelta(days=HISTORY_CALENDAR_DAYS)).strftime("%Y-%m-%d")
    # 미니차트: 8/8 전체통과 종목 + v2 진입 후보(GO/READY/BREAKOUT_UNCONFIRMED)
    chart_states = {v2_states.GO_BREAKOUT, v2_states.GO_PULLBACK, v2_states.READY,
                    v2_states.BREAKOUT_UNCONFIRMED}
    chart_mask = (df["전체통과(8개AND)"] == True) | (df["EntryState"].isin(chart_states))  # noqa: E712
    chart_df = df[chart_mask].head(120)
    chart_codes = list(zip(chart_df["종목코드"], chart_df["종목명"]))
    charts = build_chart_data(chart_codes, chart_start_date)
    chart_path = OUTPUT_DIR / f"chart_data_{cfg.file_prefix}.json"
    chart_path.write_text(json.dumps(charts, ensure_ascii=False), encoding="utf-8")
    logger.info("차트 데이터 생성 완료: %s (%d/%d종목)", chart_path, len(charts), len(chart_df))

    if not args.skip_sheets:
        upload_to_google_sheets(df, run_date, cfg)
    else:
        logger.info("--skip-sheets 지정됨: 구글시트 업로드 생략")

    elapsed = time.time() - t0
    ok_count = int((df["상태"] == "OK").sum())
    excluded_count = int((df["상태"] == "확인불가").sum())
    logger.info(
        "--- [%s] 완료 --- 총 %d종목 | 정상판정 %d | 확인불가/제외 %d | 8개조건전부통과 %d | 소요시간 %.1f초",
        cfg.label, len(df), ok_count, excluded_count, len(pass_df), elapsed,
    )


def main():
    parser = argparse.ArgumentParser(description="SEPA 추세 템플릿 1차 스크리너")
    parser.add_argument("--market", choices=["KR", "US", "ALL"], default="KR",
                         help="KR=한국(코스피/코스닥), US=미국(S&P500), ALL=둘 다 순차 실행 (기본: KR)")
    parser.add_argument("--top-n", type=int, default=TOP_N_DEFAULT, help="한국 시장 시가총액 상위 몇 종목을 대상으로 할지 (미국은 S&P500 전체 고정)")
    parser.add_argument("--limit", type=int, default=None, help="개발/테스트용: 유니버스를 앞에서부터 N종목으로 제한")
    parser.add_argument("--workers", type=int, default=MAX_WORKERS_DEFAULT, help="동시 요청 스레드 수")
    parser.add_argument("--skip-sheets", action="store_true", help="구글시트 업로드를 강제로 건너뜀")
    parser.add_argument("--universe-mode", choices=["liquidity", "legacy_market_cap"], default=None,
                        help="KR 유니버스 선정 방식 (기본: sepa/config.py 의 값 = liquidity)")
    parser.add_argument("--skip-v2", action="store_true",
                        help="SEPA Screener v2 단계(SETUP/ENTRY/EXIT/RS v2)를 생략하고 레거시 8조건만")
    args = parser.parse_args()

    # 실행 서버의 로컬 시간대(GitHub Actions는 UTC)와 무관하게 한국 날짜로 고정
    run_date = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d")
    markets = ["KR", "US"] if args.market == "ALL" else [args.market]

    logger.info("=== SEPA 추세 템플릿 스크리닝 시작 (%s, 대상 시장: %s) ===", run_date, ", ".join(markets))
    for market_key in markets:
        run_market(market_key, run_date, args)
    logger.info("=== 전체 완료 ===")


if __name__ == "__main__":
    main()
