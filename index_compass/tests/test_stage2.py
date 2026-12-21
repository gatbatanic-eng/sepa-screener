"""2단계 회귀 테스트: 라벨, 라벨 성숙, 신호 시차 정렬, 체결·수익 귀속, 비용."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import index_compass  # noqa: F401
from index_compass import calendars as C, cash, execution, features as F, labels as L


def _prices(cal="XNYS", start="2021-01-01", end="2022-12-30", seed=1):
    d = C.sessions(cal, start, end)
    rng = np.random.default_rng(seed)
    return pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(d)))), index=d)


# ---------------------------------------------------------------- 라벨
def test_execution_next_day_and_horizon_dates():
    p = _prices()
    lab = L.build_labels(p, "XNYS", (20, 60))
    s = p.index
    i = 100
    t = s[i]
    assert lab.loc[t, "e"] == s[i + 1]
    assert lab.loc[t, "end_20"] == s[i + 21]
    assert lab.loc[t, "end_60"] == s[i + 61]          # 60일 정답 = t+61 거래일
    assert lab.loc[t, "R60"] == pytest.approx(p.iloc[i + 61] / p.iloc[i + 1] - 1)


def test_last_rows_unconfirmed_not_zero():
    p = _prices()
    lab = L.build_labels(p, "XNYS", (20, 60), last_data_date=p.index[-1])
    assert lab["A0_20"].iloc[-21:].isna().all() and lab["A0_20"].iloc[-22:-21].notna().all()
    assert lab["C"].iloc[-61:].isna().all() and lab["C"].iloc[-62:-61].notna().all()
    assert lab["end_60"].iloc[-1] > p.index[-1]     # 종료일은 달력으로 계속 계산(값은 미확정)


def test_C_running_peak_and_C2_definition():
    d = C.sessions("XNYS", "2022-01-03", "2022-06-30")
    v = np.full(len(d), 100.0)
    v[1:] = 100.0
    v[5:10] = 120.0       # e 이후 고점
    v[10] = 107.0         # 고점 120 대비 −10.8% (진입가 100 대비로는 +7%)
    v[11:] = 115.0
    p = pd.Series(v, index=d)
    lab = L.build_labels(p, "XNYS", (20, 60))
    t = d[0]              # e = d[1]
    assert lab.loc[t, "C"] == 1.0          # 경로 고점 대비 하락
    assert lab.loc[t, "C2"] == 0.0         # 진입가 대비로는 하락 아님
    assert lab.loc[t, "C_worst_dd"] == pytest.approx(107 / 120 - 1)


def test_cash_excess_label_uses_e_to_e_plus_h_cash():
    d = C.sessions("XNYS", "2022-01-03", "2022-12-30")
    p = pd.Series(100 * 1.0001 ** np.arange(len(d)), index=d)      # 하루 +0.01%
    hi = cash.daily_growth(pd.Series(10.0, index=d), d)            # 연 10% 현금 > 자산
    lo = cash.daily_growth(pd.Series(0.0, index=d), d)
    t = d[10]
    assert L.build_labels(p, "XNYS", (20, 60), cash_ret=hi).loc[t, "A"] == 0.0
    assert L.build_labels(p, "XNYS", (20, 60), cash_ret=lo).loc[t, "A"] == 1.0
    lab = L.build_labels(p, "XNYS", (20, 60), cash_ret=hi)
    e, end = lab.loc[t, "e"], lab.loc[t, "end_20"]
    expect = (1 + hi[(hi.index > e) & (hi.index <= end)]).prod() - 1
    assert lab.loc[t, "cash20"] == pytest.approx(expect)


def test_cash_missing_gives_nan_not_label():
    p = _prices()
    lab = L.build_labels(p, "XNYS", (20, 60), cash_ret=None)
    assert lab["A"].isna().all() and lab["B"].isna().all()


def test_future_price_change_does_not_alter_confirmed_past_labels():
    p = _prices()
    lab1 = L.build_labels(p, "XNYS", (20, 60))
    cut = p.index[300]
    p2 = p.copy()
    p2[p2.index > cut] *= 0.5
    lab2 = L.build_labels(p2, "XNYS", (20, 60))
    done = lab1["end_60"] <= cut
    pd.testing.assert_frame_equal(lab1[done], lab2[done])


def test_maturity_cutoff_exact_boundary():
    p = _prices()
    lab = L.build_labels(p, "XNYS", (20, 60))
    t0 = p.index[400]
    T0 = C.us_decision_utc(t0)                     # 테스트 첫 판단 시각
    m = L.matured(lab, "C", T0)
    ok = lab.index[m]
    assert lab.loc[ok, "known_utc_C"].max() < T0
    # t0 자신의 종가는 판단 전에 확정 → 종료일이 t0 인 행은 사용 가능, t0+1 인 행은 불가
    assert lab.loc[lab["end_60"] == t0].index[0] in ok
    assert lab.loc[lab["end_60"] == p.index[401]].index[0] not in ok
    assert not L.matured(lab, "C", T0)[lab["C"].isna()].any()


def test_tr_index_past_unchanged_by_future_dividend():
    adj = pd.Series([10.0, 10.5, 11.0, 11.2], index=pd.bdate_range("2022-01-03", periods=4))
    tr1 = L.tr_from_adjclose(adj)
    adj2 = adj * 0.97                                  # 미래 배당으로 과거 수정종가 전체가 다시 계산됨
    adj2.iloc[-1] = 11.5
    tr2 = L.tr_from_adjclose(adj2)
    pd.testing.assert_series_equal(tr1.iloc[:3], tr2.iloc[:3])


# ---------------------------------------------------------------- 신호 정렬
def _rule_close(cal):
    return {"type": "market_close", "calendar": cal}


def test_kr_decision_sees_previous_us_close_only():
    us = _prices("XNYS", "2022-01-03", "2022-03-31")
    f = pd.DataFrame({"x": us})
    kr_days = C.sessions("XKRX", "2022-03-01", "2022-03-10")
    dec = F.decision_times(kr_days, "XKRX")
    m = F.attach_asof(dec, f, _rule_close("XNYS"), "us", 10)
    assert m.loc["2022-03-07", "obs_us"] == pd.Timestamp("2022-03-04")   # 한국 월 → 미국 금
    assert m.loc["2022-03-04", "obs_us"] == pd.Timestamp("2022-03-03")   # 한국 금 → 미국 목
    assert m.loc["2022-03-07", "x"] == us.loc["2022-03-04"]


def test_us_friday_decision_sees_korean_friday_close():
    kr = _prices("XKRX", "2022-01-03", "2022-03-31")
    us_days = C.sessions("XNYS", "2022-03-01", "2022-03-10")
    m = F.attach_asof(F.decision_times(us_days, "XNYS"), pd.DataFrame({"x": kr}), _rule_close("XKRX"), "kr", 10)
    assert m.loc["2022-03-04", "obs_kr"] == pd.Timestamp("2022-03-04")


def test_stale_observation_becomes_nan_not_filled():
    s = pd.Series([1.0, 2.0], index=pd.to_datetime(["2022-01-03", "2022-01-04"]))
    days = C.sessions("XNYS", "2022-01-03", "2022-02-28")
    m = F.attach_asof(F.decision_times(days, "XNYS"), pd.DataFrame({"x": s}), _rule_close("XNYS"), "s", 10)
    assert m.loc["2022-01-10", "x"] == 2.0
    assert np.isnan(m.loc["2022-02-28", "x"])


def test_lagged_publication_respected():
    d = C.sessions("XNYS", "2022-02-01", "2022-03-30")
    s = pd.Series(np.arange(len(d), dtype=float), index=d)
    rule = {"type": "lagged", "calendar": "XNYS", "lag_bdays": 1, "time": "16:30", "tz": "America/New_York"}
    kr_days = C.sessions("XKRX", "2022-03-07", "2022-03-08")
    m = F.attach_asof(F.decision_times(kr_days, "XKRX"), pd.DataFrame({"x": s}), rule, "r", 10)
    # 한국 3/7(월) 20시 = 뉴욕 3/7 06~07시 → 3/4(금) 값은 3/7 16:30 공개 전 → 3/3 값
    assert m.loc["2022-03-07", "obs_r"] == pd.Timestamp("2022-03-03")


def test_features_invariant_to_future_changes():
    p = _prices("XNYS", "2018-01-01", "2022-12-30")
    days = p.index
    dec = F.decision_times(days, "XNYS")
    f1 = F.attach_asof(dec, F.own_features(p), _rule_close("XNYS"), "own", 10)
    cut = days[900]
    p2 = p.copy()
    p2[p2.index > cut] = p2[p2.index > cut] * 3
    p3 = p[p.index <= cut]
    f2 = F.attach_asof(dec, F.own_features(p2), _rule_close("XNYS"), "own", 10)
    f3 = F.attach_asof(dec, F.own_features(p3), _rule_close("XNYS"), "own", 10)
    past = days <= cut
    pd.testing.assert_frame_equal(f1[past], f2[past])
    pd.testing.assert_frame_equal(f1[past], f3[past])


def test_percentile_uses_only_past_window():
    x = pd.Series(np.arange(10, dtype=float))
    r = F.pct_rank(x, 5)
    assert r.iloc[:4].isna().all() and r.iloc[4] == 1.0
    x2 = x.copy(); x2.iloc[7:] = -100
    assert F.pct_rank(x2, 5).iloc[:7].equals(r.iloc[:7])


# ---------------------------------------------------------------- 체결·비용
def _flat_cash(days):
    return pd.Series(0.0, index=days)


def test_weight_change_return_attribution():
    days = C.sessions("XNYS", "2022-03-01", "2022-03-04")   # 화 수 목 금
    p = pd.Series([100.0, 110.0, 99.0, 99.0], index=days)
    tgt = pd.Series([0.5], index=[days[0]])                 # 화요일 판단 → 수요일 종가 체결
    r = execution.simulate(p, _flat_cash(days), tgt, cost=0.0, w0=1.0)
    assert r.loc[days[1], "gross_ret"] == pytest.approx(0.10)        # 화→수 는 기존 100%
    assert r.loc[days[2], "gross_ret"] == pytest.approx(0.5 * -0.10)  # 수→목 부터 새 50%


def test_cost_on_drifted_weight_difference():
    days = C.sessions("XNYS", "2022-03-01", "2022-03-03")
    p = pd.Series([100.0, 100.0, 120.0], index=days)
    tgt = pd.Series([0.5], index=[days[1]])                 # 수요일 판단 → 목요일 종가 체결
    r = execution.simulate(p, _flat_cash(days), tgt, cost=0.001, w0=0.5)
    w_drift = 0.5 * 1.2 / (1 + 0.5 * 0.2)                    # 0.5454...
    assert r.loc[days[2], "turnover"] == pytest.approx(w_drift - 0.5)
    assert r.loc[days[2], "cost"] == pytest.approx((w_drift - 0.5) * 0.001)


def test_cash_interest_over_weekend_in_account():
    days = C.sessions("XNYS", "2022-03-03", "2022-03-07")   # 목 금 월
    p = pd.Series(100.0, index=days)
    cr = cash.daily_growth(pd.Series(3.65, index=days), days)
    r = execution.simulate(p, cr, pd.Series(dtype=float), cost=0.0, w0=0.0)
    assert r.loc[days[2], "gross_ret"] == pytest.approx(0.0365 * 3 / 365)


def test_missing_cash_stops_instead_of_filling():
    days = C.sessions("XNYS", "2022-03-03", "2022-03-07")
    p = pd.Series(100.0, index=days)
    with pytest.raises(ValueError):
        execution.simulate(p, pd.Series(np.nan, index=days), pd.Series(dtype=float), 0.0, 0.5)
