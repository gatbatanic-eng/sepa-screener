import json

import numpy as np
import pandas as pd
import pytest

from industry_follow import run as R

T = lambda s: pd.Timestamp(s, tz="UTC")


@pytest.fixture
def P():
    d = pd.bdate_range("2025-11-03", "2027-03-31"); n = np.arange(len(d))
    return pd.DataFrame({k: 100 * np.exp(n * (i - 10) * 1e-4) for i, k in enumerate([*R.ETF, R.MARKET])}, index=d)


def test_저장기간():
    assert R.signal_month(T("2027-01-01 03:23")) == pd.Period("2026-12") and R.signal_month(T("2027-01-07 00:00")) is None
    assert R.signal_month(T("2026-12-03 03:00")) is None                       # 첫 기록은 12월분


def test_한번만_저장하고_미래가격을_안_씀(P, tmp_path, monkeypatch):
    monkeypatch.setattr(R, "HERE", tmp_path); now = T("2027-01-01 03:23"); Q = R.closed(P, now)
    assert R.save(Q, now) == "저장함"; f = tmp_path / "history" / "2026-12.json"; a = f.read_text(encoding="utf-8"); x = json.loads(a)
    assert x["signal_date"] == "2026-12-31" and x["picks"] == list(R.ETF)[::-1][:5]
    assert R.save(Q.iloc[:, ::-1] * 2, T("2027-01-03 03:23")) == "이미 저장됨" and f.read_text(encoding="utf-8") == a
    Z = P.copy(); Z.loc["2027-01-01":] = 1.0; pd.testing.assert_series_equal(R.rank(Z, pd.Timestamp("2026-12-31")), R.rank(P, pd.Timestamp("2026-12-31")))


def test_월말값이_없으면_기다림(P, tmp_path, monkeypatch):
    monkeypatch.setattr(R, "HERE", tmp_path); Q = P[P.index < "2026-12-31"]
    assert R.save(Q, T("2027-01-01 03:23")) == "월말 종가가 아직 없음" and R.save(Q, T("2027-01-03 03:23")) == "저장함"


def test_후보가_많이_빠지면_중단(P, tmp_path, monkeypatch):
    monkeypatch.setattr(R, "HERE", tmp_path)
    with pytest.raises(RuntimeError):
        R.save(P[[*list(R.ETF)[:20], R.MARKET]][:"2026-12-31"], T("2027-01-01 03:23"))


def test_장중_값은_버림(P):
    assert R.closed(P, T("2027-01-04 18:00")).index[-1] == pd.Timestamp("2027-01-01") and R.closed(P, T("2027-01-04 21:31")).index[-1] == pd.Timestamp("2027-01-04")


def test_채점(P):
    r = [dict(month="2026-12", saved_at="2027-01-04T17:59:00+00:00", picks=["SMH", "IGV"]), dict(month="2027-01", saved_at="2027-02-01T18:01:00+00:00", picks=["IGV", "FDN"])]
    a, b = R.score(P, r)
    assert (a["entry"], a["exit"], a["open"]) == ("2027-01-04", "2027-02-02", False) and b["open"]      # 13시(뉴욕) 뒤 저장은 다음 거래일 종가
    g = P.loc["2027-02-02"] / P.loc["2027-01-04"]
    assert a["traded"] == 1 and a["ret"] == pytest.approx(.999 * (g.SMH + g.IGV) / 2 - 1) and a["market"] == pytest.approx(g.VTI - 1)
    assert 0.99 < b["traded"] < 1.01                                              # 절반을 팔고 절반을 삼


def test_프렌치는_시작달부터_한번만():
    ix = pd.period_range("2025-06", "2027-03", freq="M"); I = pd.DataFrame({f"i{k}": (k + 1) / 1000 for k in range(8)}, index=ix); F = pd.DataFrame({"Mkt-RF": .01, "RF": .001}, index=ix)
    q = R.french_rows(I, F, {"2027-02"})
    assert [x["month"] for x in q] == ["2027-01", "2027-03"] and q[0]["picks"].split() == ["i7", "i6", "i5", "i4", "i3"] and q[0]["ret"] == pytest.approx(.006 - .02 / 12)


def test_보고서(P):
    assert "미리보기" in R.report([], [], pd.DataFrame(), "x", P[:"2026-12-24"])
    r = [dict(month=m, signal_date="2026-12-31", saved_at=s, picks=["SMH"], ret12={"SMH": .5}) for m, s in (("2026-12", "2027-01-01T03:23:00+00:00"), ("2027-01", "2027-02-01T03:23:00+00:00"))]
    t = R.report(r, R.score(P, r), pd.DataFrame(), "x", P); assert "1개월 누적" in t and "진행 중" in t and "반도체(SMH) | +50.0%" in t


def test_시세가_사라져도_멈추지_않고_끝난달은_고정(P, tmp_path, monkeypatch):
    monkeypatch.setattr(R, "HERE", tmp_path); r = [dict(month="2026-12", saved_at="2027-01-01T04:00:00+00:00", picks=["SMH", "IGV"]), dict(month="2027-01", saved_at="2027-02-01T04:00:00+00:00", picks=["IGV", "FDN"])]
    a = R.score(P, r); (tmp_path / "results").mkdir(); pd.DataFrame(a).assign(picks=[" ".join(x["picks"]) for x in a]).to_csv(tmp_path / "results" / "etf.csv", index=False)
    b = R.score(P.drop(columns="IGV"), r, R.frozen())
    assert b[0]["ret"] == pytest.approx(a[0]["ret"]) and b[0]["picks"] == ["SMH", "IGV"] and b[0]["missing"] == "" and b[1]["missing"] == "IGV" and np.isfinite(b[1]["ret"])
