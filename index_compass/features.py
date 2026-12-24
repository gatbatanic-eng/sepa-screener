"""2단계 신호 가공과 시간 정렬.

원칙
- 신호는 각 계열의 '자기 관측일' 위에서 과거 관측만으로 계산한다(20관측 전 대비 변화 등).
- 판단 시각마다, 그 시각까지 '공개된' 마지막 관측값을 붙인다(merge_asof, 공개 시각 기준).
  한국 자산: t 20:00 KST / 미국 자산: t 다음 한국 날짜 07:00 KST.
- 관측일이 판단일보다 max_stale_days 넘게 오래되면 결측. 0이나 중립값으로 채우지 않는다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .calendars import available_utc, kr_decision_utc, us_decision_utc, KST
from .guard import read_dev_csv
from .labels import tr_from_adjclose
from .settings import load_config


# ------------------------------------------------------------ 원계열
def asset_price(sid: str, cfg: dict | None = None) -> pd.Series:
    cfg = cfg or load_config()
    df = read_dev_csv(sid)
    df = df[~df.index.duplicated(keep="last")]
    field = cfg["stage2"]["price_field"][sid]
    if field == "TR_from_AdjClose":
        return tr_from_adjclose(df["AdjClose"]).rename(sid)
    return df[field].dropna().rename(sid)


def raw_series(sid: str) -> pd.Series:
    df = read_dev_csv(sid)
    return df[~df.index.duplicated(keep="last")]["Close"].dropna().rename(sid)


# ------------------------------------------------------------ 관측일 위 가공
def own_features(p: pd.Series) -> pd.DataFrame:
    lr = np.log(p / p.shift(1))
    f = pd.DataFrame(index=p.index)
    f["ret_20"] = p / p.shift(20) - 1
    f["ret_60"] = p / p.shift(60) - 1
    f["trend_200"] = p / p.rolling(200, min_periods=200).mean() - 1
    f["mom_12m"] = p / p.shift(252) - 1
    f["dd_252"] = p / p.rolling(252, min_periods=252).max() - 1
    f["vol_20"] = lr.rolling(20, min_periods=20).std() * np.sqrt(252)
    return f


def pct_rank(x: pd.Series, window: int) -> pd.Series:
    """직전 window 관측(현재 포함) 안에서 현재 값의 백분위(0~1). 관측이 window 미만이면 결측."""
    return x.rolling(window, min_periods=window).apply(lambda a: (a[:-1] < a[-1]).mean(), raw=True)


def macro_features(cfg: dict) -> dict[str, pd.DataFrame]:
    """출처 계열별 가공 신호 (관측일 인덱스). 키 = 출처 계열 id."""
    s2 = cfg["stage2"]
    lag, W = s2["change_lag"], s2["percentile_window"]
    out: dict[str, pd.DataFrame] = {}
    for sid in set(s2["rate_signals"] + s2["pct_signals"] + s2["pricechg_signals"] + s2["level_signals"]):
        x = raw_series(sid)
        f = pd.DataFrame(index=x.index)
        if sid in s2["rate_signals"]:
            f[f"{sid}_lvl"] = x
            f[f"{sid}_chg{lag}bp"] = (x - x.shift(lag)) * 100
        if sid in s2["pct_signals"]:
            f[f"{sid}_pct3y"] = pct_rank(x, W)
        if sid in s2["pricechg_signals"]:
            f[f"{sid}_chg{lag}"] = x / x.shift(lag) - 1
        if sid in s2["level_signals"]:
            f[f"{sid}_lvl"] = x
        out[sid] = f
    return out


def rel_strength(cfg: dict) -> dict[str, tuple[pd.DataFrame, str]]:
    """같은 거래소 두 자산의 종가 비율 → rs_lag 관측 변화. (값, 공개 규칙 키)"""
    s2 = cfg["stage2"]
    out = {}
    for name, (a, b) in s2["rel_strength"].items():
        pa, pb = asset_price(a, cfg), asset_price(b, cfg)
        r = (pa / pb).dropna()
        out[name] = (pd.DataFrame({f"{name}_{s2['rs_lag']}": r / r.shift(s2["rs_lag"]) - 1}),
                     cfg["assets"][a]["publish"])
    return out


# ------------------------------------------------------------ 시간 정렬
def decision_times(dates: pd.DatetimeIndex, calendar: str) -> pd.Series:
    fn = kr_decision_utc if calendar == "XKRX" else us_decision_utc
    return pd.Series([fn(d) for d in dates], index=dates, name="decision_utc")


def attach_asof(dec: pd.Series, feat: pd.DataFrame, rule: dict, tag: str, max_stale_days: int) -> pd.DataFrame:
    """판단 시각(dec)마다 공개된 마지막 관측 행을 붙인다. 오래된 관측은 결측 처리."""
    f = feat.copy()
    f["_avail"] = pd.DatetimeIndex(available_utc(f.index, rule).to_numpy()).as_unit("ns")
    f["_obs"] = f.index
    f = f.dropna(subset=["_avail"]).sort_values(["_avail", "_obs"], kind="stable")
    left = pd.DataFrame({"_dec": pd.DatetimeIndex(dec.to_numpy()).as_unit("ns"), "_t": dec.index}).sort_values("_dec", kind="stable")
    m = pd.merge_asof(left, f, left_on="_dec", right_on="_avail", direction="backward",
                      allow_exact_matches=True)
    m = m.set_index("_t").reindex(dec.index)
    dec_local = m["_dec"].dt.tz_convert(KST).dt.tz_localize(None).dt.normalize()
    age = (dec_local - m["_obs"]).dt.days
    cols = [c for c in feat.columns]
    stale = age.isna() | (age > max_stale_days)
    m.loc[stale, cols] = np.nan
    m[f"obs_{tag}"] = m["_obs"]
    m[f"age_{tag}"] = age
    return m[cols + [f"obs_{tag}", f"age_{tag}"]]


def build_features(sid: str, cfg: dict | None = None) -> pd.DataFrame:
    cfg = cfg or load_config()
    spec = cfg["assets"][sid]
    rules = cfg["publish_rules"]
    stale = cfg["stage2"]["max_stale_days"]
    p = asset_price(sid, cfg)
    dec = decision_times(p.index, spec["calendar"])
    parts = [attach_asof(dec, own_features(p), rules[spec["publish"]], "own",
                         stale.get(spec["publish"], stale["default"]))]
    all_specs = {**cfg["signals"], **cfg["cash"]}
    for src, f in sorted(macro_features(cfg).items()):
        rk = all_specs[src]["publish"]
        parts.append(attach_asof(dec, f, rules[rk], src, stale.get(rk, stale["default"])))
    for name, (f, rk) in sorted(rel_strength(cfg).items()):
        parts.append(attach_asof(dec, f, rules[rk], name, stale.get(rk, stale["default"])))
    out = pd.concat([dec] + parts, axis=1)
    out.index.name = "t"
    return out


def feature_columns(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if not (c.startswith("obs_") or c.startswith("age_") or c == "decision_utc")]
