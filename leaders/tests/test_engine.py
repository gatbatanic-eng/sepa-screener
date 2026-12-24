import numpy as np
import pandas as pd
import pytest
from leaders import engine as E


def world(n=40, T=900, seed=0, drift=0.0):
    g = np.random.default_rng(seed); d = pd.bdate_range("2010-01-04", periods=T)
    mu = np.linspace(-drift, drift, n)
    return pd.DataFrame(100 * np.exp(np.cumsum(g.normal(mu, .01, (T, n)), 0)), d, [f"S{i}" for i in range(n)])


def scores(P):
    ok = P.notna(); ind = {s: f"I{i % 5}" for i, s in enumerate(P)}
    G = E.group_index(P.pct_change(fill_method=None), E.members(list(P), [ind[s] for s in P]), ok)
    return G, E.stock_score(P, E.group_score(G), ind, ok)


def test_no_future_leak():
    P = world(); Q = P.copy(); c = P.index[600]; Q.loc[Q.index > c] *= np.random.default_rng(1).uniform(.5, 2, (299, 40))
    (g1, s1), (g2, s2) = scores(P), scores(Q)
    pd.testing.assert_frame_equal(g1[:c], g2[:c]); pd.testing.assert_frame_equal(s1[:c], s2[:c])


def test_forward_return_starts_next_day():
    P = world(); f = E.evaluate(P.shift(-1) / P - 1, P, 1, "2011-01-01")      # 내일 수익을 미리 알아도 t+1 이후 채점이므로 이득이 없어야 한다
    assert abs(f["t"]) < 3
    g = E.evaluate(P.shift(-2) / P.shift(-1) - 1, P, 1, "2011-01-01")          # t+1→t+2 를 알면 반드시 이긴다
    assert g["초과수익"] > .01 and g["적중률"] > .95


def test_detects_real_persistence_and_not_noise():
    s = lambda P: E.evaluate(P / P.shift(63) - 1, P, 21, "2010-06-01")
    assert E.grade(s(world(drift=.002))) == "높음"
    assert np.mean([E.grade(s(world(seed=k))) in ("높음",) for k in range(20)]) <= .1


def test_groups_need_three_members_and_grade_rules():
    assert E.members(["a", "b", "c", "d"], ["x", "x", "x", "y"]) == {"x": ["a", "b", "c"]}
    r = {"t": 3.5, "앞절반": 1, "뒤절반": 1}
    assert E.grade(r) == "높음" and E.grade(r, True) == "보통" and E.grade({**r, "뒤절반": -1}) == "낮음" and E.grade({**r, "t": -2.5}) == "되돌림"
    assert E.nw_t(np.random.default_rng(0).normal(1, 1, 400), 0) == pytest.approx(20, abs=3)


def test_real_jumps_are_kept_and_split_errors_removed():
    r = pd.DataFrame({"a": [0, 1.77, -.5]}); on, off = r == r, pd.DataFrame({"a": [False] * 3})
    assert not E.bad_ticks(r, on, "us").any().any()
    k = pd.DataFrame({"a": [0, -.5, .6]})
    assert E.bad_ticks(k, on, "kr")["a"].tolist() == [False, True, True] and not E.bad_ticks(k, off, "kr").any().any()
