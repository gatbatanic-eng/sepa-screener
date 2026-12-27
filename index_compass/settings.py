"""설정(config.yaml) 읽기와 경로 계산."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.yaml"


@lru_cache(maxsize=4)
def load_config(path: str | None = None) -> dict:
    with open(path or CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def path_of(key: str, cfg: dict | None = None) -> Path:
    cfg = cfg or load_config()
    return (ROOT / cfg["paths"][key]).resolve()


def dev_end(cfg: dict | None = None) -> pd.Timestamp:
    return pd.Timestamp((cfg or load_config())["dev_end_date"])


def dev_start(cfg: dict | None = None) -> pd.Timestamp:
    return pd.Timestamp((cfg or load_config())["dev_start_date"])


def all_series(cfg: dict | None = None) -> dict:
    """assets·signals·cash를 한 사전으로 (id → spec, role 포함)."""
    cfg = cfg or load_config()
    out = {}
    for role in ("assets", "signals", "cash"):
        for sid, spec in (cfg.get(role) or {}).items():
            out[sid] = {**spec, "role": role}
    return out
