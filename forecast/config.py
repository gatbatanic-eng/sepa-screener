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
REPLAY_STEP = 5            # 과거 재현 간격. 실제 운영(주 1회)과 같게 둔다
REPLAY_RECENT_YEARS = 5
GIVE_UP_DAYS = 56          # 만기 뒤 이만큼 지나도 가격이 없으면 채점 불가


def load(path: Path | None = None) -> dict:
    return yaml.safe_load((path or Path(__file__).with_name("config.yaml")).read_text(encoding="utf-8"))
