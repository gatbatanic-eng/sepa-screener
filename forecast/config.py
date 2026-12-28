"""고정 규칙. 바꾸면 METHOD도 새 이름으로 바꾸고 FORECAST.md에 사유를 남긴다."""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
METHOD = "vol-mix-v1"
START = "1995-01-01"
HORIZONS = (5, 20, 60)
GROUPS = ("index", "stock")
QUANTILES = (0.1, 0.5, 0.9)
RECENT_WEIGHT = 0.6
EWM_SPAN = 30
MIN_LONG_VOL = 250
MIN_HISTORY = 750
TREND_PRIOR = 20
NO_SIGNAL = 0.05

MIN_N = 30
MIN_WINDOWS = 5
CALIBRATE_DAYS = 28
STEP_LIMIT = 0.10
MULTIPLIER_RANGE = (0.7, 1.5)
REPLAY_STEP = 5            # 과거 재현 간격(거래일). 매일 뽑아도 겹침만 늘고 독립 구간 수는 같다
REPLAY_RECENT_YEARS = 5
# 거래일 d의 종가가 확정됐다고 보는 시각과 다음 거래일 장이 열려 기록을 막는 시각: (d로부터 며칠 뒤, UTC 시)
# 미국은 장 마감 직후 Yahoo 일봉이 확정 전일 수 있어 다음 날 04시부터 쓴다. 개장은 서머타임(13:30 UTC)보다 이르게 둔다.
CLOSE_FINAL = {"kr": (0, 9), "us": (1, 4)}
NEXT_OPEN = {"kr": (0, 0), "us": (0, 13)}      # 다음 평일 기준
GIVE_UP_DAYS = 56          # 만기 뒤 이만큼 지나도 가격이 없으면 채점 불가

# 아침 예측(개장 전 한국장)
MORNING_METHOD = "us-overnight-v1"
MORNING_RIDGE = 0.1
MORNING_MIN_HISTORY = 500
MORNING_OPENS = (21, 30)   # UTC. 이 시각부터 다음 날 00시(한국 개장) 전까지만 기록한다. VIX 마감(겨울 21:15) 뒤다
MORNING_MIN_DAYS = 20      # 하루짜리 예측은 겹치지 않으므로 날짜 수로 판단한다
WEAK_SIGNAL = 0.55         # 오를 확률과 내릴 확률 중 큰 쪽이 이보다 작으면 "뚜렷한 방향 없음"


def load(path: Path | None = None) -> dict:
    return yaml.safe_load((path or Path(__file__).with_name("config.yaml")).read_text(encoding="utf-8"))
