import numpy as np
import pandas as pd
import pytest
from index_compass.calendars import sessions
from research.published_strategies import lab as L

COLS = ["US", "INTL", "EM", "SMALL", "REIT", "COMM", "LTB", "ITB", "AGG", "TIPS", "GOLD"]


def data(seed=1):
    s = sessions("XNYS", "2000-01-03", "2005-12-30"); g = np.random.default_rng(seed)
    P = pd.DataFrame(100 * np.exp(np.cumsum(g.normal(2e-4, .01, (len(s), len(COLS))), 0)), s, COLS)
    cr = pd.Series(1e-4, s); P["CASH"] = (1 + cr).cumprod()
    return P, cr


@pytest.mark.parametrize("n", ["BH", "6040"] + list(L.PUB))
def test_future_does_not_change_past(n):
    P, cr = data(); c = pd.Timestamp("2004-06-30"); Q = P.copy(); Q.loc[Q.index > c] *= 3
    a = L.account(P, cr, L.targets(n, P, "2003-01-01"), "2003-01-01")
    b = L.account(Q, cr, L.targets(n, Q, "2003-01-01"), "2003-01-01")
    pd.testing.assert_series_equal(a[0][:c], b[0][:c]); pd.testing.assert_frame_equal(a[1][:c], b[1].reindex(columns=a[1].columns, fill_value=0.)[:c])
    assert (a[1].sum(axis=1) <= 1 + 1e-9).all()


def test_execution_next_day_and_cost():
    P, cr = data(); d = P.index[300]
    nav, W, T = L.account(P, cr, {d: {"US": 1.0}, P.index[310]: {"AGG": 1.0}}, None)
    assert nav.index[0] == P.index[301] and nav.iloc[0] == pytest.approx(.999)
    assert nav.iloc[10] == pytest.approx(.999 * P["US"].iloc[311] / P["US"].iloc[301] * .998)   # 매도+매수 비용
    assert W["AGG"].iloc[10] == 1 and T.iloc[10] == pytest.approx(2)


def test_month_end_excludes_unfinished_last_day_and_haa_canary():
    P, _ = data(); dd = L.decision_days(P.index)
    assert dd[0] == pd.Timestamp("2000-01-31") and dd[-1] < P.index[-1]
    P["TIPS"] = np.linspace(200, 100, len(P)); P["ITB"] = np.linspace(200, 100, len(P))
    assert L.weights("HAA", P, dd[30]) == {}          # 물가채 하락, 중기국채도 약함 → 현금


def test_verdict_handles_numpy_bool():
    f, t = np.bool_(False), np.bool_(True)
    assert [L.verdict(t, t, f), L.verdict(t, t, None), L.verdict(t, t, t), L.verdict(f, t, None), L.verdict(t, f, t)] == ["탈락", "보류", "통과", "탈락", "탈락"]


def test_lookback_uses_month_end_prices():
    P, _ = data(); d = pd.Timestamp("2004-02-27")     # 2월 마지막 거래일
    assert L.at(P["US"], d, 1) == P["US"][pd.Timestamp("2004-01-30")] and L.at(P["US"], d, 3) == P["US"][pd.Timestamp("2003-11-28")]
