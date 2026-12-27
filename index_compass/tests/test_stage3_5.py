"""3~5단계 회귀 테스트(합성 자료)."""
import numpy as np
import pandas as pd
import pytest

import index_compass  # noqa: F401
from index_compass import backtest as B, calendars as C, guard, labels as L, model as M, policy as P, settings
from index_compass.features import decision_times, own_features

CFG = settings.load_config()


def panel(seed=0, mutate_after=None, drop_after=None):
    d = C.sessions("XNYS", "1999-01-04", "2008-12-31")
    rng = np.random.default_rng(seed)
    p = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, .012, len(d)))), index=d)
    z = {c: pd.Series(rng.normal(0, 1, len(d)), index=d) for c in ("a", "b", "c", "e", "f", "g")}
    if mutate_after:
        k = d > pd.Timestamp(mutate_after)
        p[k] *= 1 + np.sin(np.arange(k.sum())) * .3
        for v in z.values():
            v[k] = 9.0
    if drop_after:
        d = d[d <= pd.Timestamp(drop_after)]; p = p[d]; z = {c: v[d] for c, v in z.items()}
    x = own_features(p)
    x["VIX_lvl"] = 20 + 5 * z["a"]; x["VIX_pct3y"] = (z["a"].clip(-1, 1) + 1) / 2
    x["BAA10Y_lvl"] = 2 + z["b"] / 5; x["BAA10Y_chg20bp"] = 15 * z["c"]; x["T10Y2Y_lvl"] = z["e"]
    x["FX"] = z["f"] / 30; x["RS"] = z["g"] / 20
    cash = pd.Series(0.0001, index=d)
    lab = L.build_labels(p, "XNYS", (20, 60), cash_ret=cash)
    return dict(sid="SP500", price=p, cash=cash, sub=False, lab=lab, dec=decision_times(d, "XNYS"), x=x,
                score=M.rule_score(x, CFG), sess=C.get_cal("XNYS").sessions)


YEARS = [2005, 2006]


def weights(d):
    pred = B.predict_all(d, YEARS, CFG)
    out = {m: P.discretize(B.prob_policy(pred, m, CFG, True)[0], CFG) for m in ("simple", "rule", "logit")}
    out["regime"] = P.discretize(B.regime_policy(d, YEARS, CFG)[0], CFG)
    return pd.DataFrame(out), pred["C"][0]


def test_future_change_or_delete_keeps_past_predictions_and_weights():
    cut = "2006-06-30"
    w0, p0 = weights(panel())
    for kw in ({"mutate_after": cut}, {"drop_after": cut}):
        w1, p1 = weights(panel(**kw))
        pd.testing.assert_frame_equal(w0[:cut], w1[:cut], check_freq=False)
        pd.testing.assert_frame_equal(p0[:cut], p1[:cut], check_freq=False)


def test_training_rows_are_matured_before_first_decision():
    d = panel()
    tr = M.train_mask(d["lab"], "C", d["dec"], 2006, pd.Timestamp("2000-01-01"))
    t0 = d["dec"][d["dec"].index.year == 2006].iloc[0]
    assert d["lab"].loc[tr, "known_utc_C"].max() < t0
    assert d["lab"].index[tr].max() < pd.Timestamp("2005-10-15")   # 60일 정답이라 연말 행은 빠진다


def test_score_nan_not_neutral_and_panic_first():
    x = panel()["x"].iloc[500:503].copy()
    x.iloc[0, x.columns.get_loc("FX")] = np.nan
    x.iloc[1, x.columns.get_loc("VIX_lvl")] = 50
    s = M.rule_score(x, CFG)
    assert np.isnan(s["score"].iloc[0]) and pd.isna(s["regime"].iloc[0])
    assert s["regime"].iloc[1] == "panic"


def test_discretize_rounding_bounds_and_hold():
    r = pd.Series([.84, .55, .55, .55, .55, .55, 1.7, 1.7, 1.7, 1.7, 1.7, -3], index=pd.RangeIndex(12))
    w = P.discretize(r, CFG).tolist()
    assert w[:5] == [.8] * 5 and w[5] == .6 and w[10] == 1.0
    assert P.discretize(pd.Series([-3.0]), CFG).iloc[0] == .2


def test_logit_recovers_signal_and_auc_undefined():
    rng = np.random.default_rng(0); X = rng.normal(size=(20000, 1))
    y = (rng.random(20000) < 1 / (1 + np.exp(-(0.5 + X[:, 0])))).astype(float)
    m = M.Logit(1.0).fit(X, y)
    assert m.b[0] == pytest.approx(.5, abs=.06) and m.b[1] == pytest.approx(1, abs=.06)
    assert np.isnan(M.auc([1, 1], [.1, .2]))


def test_month_end_uses_calendar_not_data_end():
    s = C.get_cal("XNYS").sessions
    d = s[(s >= "2022-01-03") & (s <= "2022-02-10")]
    assert list(P.month_ends(d, s)) == [pd.Timestamp("2022-01-31")]


def test_fixed_weight_strategy_equals_buy_hold_when_full():
    d = panel()
    raw = pd.Series(1.0, index=d["price"].index)
    met, sims = B.compare(d, raw, {y: 1.0 for y in YEARS}, YEARS, CFG, .001)
    assert met["전략"]["CAGR"] == pytest.approx(met["단순보유"]["CAGR"]) and met["전략"]["매매 횟수"] == 0


def test_unseal_end_extends_then_reseals(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ROOT", tmp_path)
    for k, days in (("dev", ["2022-12-30"]), ("sealed", ["2023-01-03", "2023-02-01"])):
        q = settings.path_of(k); q.mkdir(parents=True)
        pd.DataFrame({"Close": 1.0}, index=pd.to_datetime(days)).to_csv(q / "X.csv")
    with guard.unseal("합성 자료 테스트", end="2023-01-31"):
        assert guard.read_dev_csv("X").index.max() == pd.Timestamp("2023-01-03")
        assert guard.data_end() == pd.Timestamp("2023-01-31")
    assert guard.read_dev_csv("X").index.max() == pd.Timestamp("2022-12-30")
    assert guard.data_end() == settings.dev_end()


def test_seal_refuses_second_open_and_judges(tmp_path, monkeypatch):
    from index_compass import seal
    monkeypatch.setattr(seal, "OUT", tmp_path)
    monkeypatch.setattr(seal, "evaluate", lambda *a: pytest.fail("다시 열면 안 됨"))
    (tmp_path / "OPENED.txt").write_text("x")
    assert seal.main(["--open"]) == 1
    c = CFG["sealed_eval"]
    m = lambda s, dd, n=50: {"샤프": s, "최대낙폭": dd, "매매 횟수": n}  # noqa: E731
    base = {"단순보유": m(.4, -.3), "같은비중 고정": m(.4, -.25), "10개월 추세": m(.45, -.2)}
    assert seal.judge({**base, "전략": m(.5, -.2)}, c) == "통과"
    assert seal.judge({**base, "전략": m(.44, -.2)}, c) == "제외"
    assert seal.judge({**base, "전략": m(.5, -.2, 2)}, c) == "미판정"
    assert seal.judge({**base, "단순보유": m(.4, -.05), "전략": m(.5, -.04)}, c) == "미판정"
