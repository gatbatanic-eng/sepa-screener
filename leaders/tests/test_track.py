import numpy as np
import pandas as pd
import pytest
from leaders import track as T
from leaders.engine import LB
from leaders.screen import drop_open_day


@pytest.fixture
def day(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "DIR", tmp_path)
    d = pd.bdate_range("2027-01-04", periods=12); g = np.linspace(-.01, .01, 20)
    P = pd.DataFrame(100 * (1 + g) ** np.arange(12)[:, None], d, [f"{i:06d}.KS" for i in range(20)])
    S = pd.DataFrame({k: g for k in [*LB, "지속"]}, P.columns); S["섹터"] = [f"s{i // 4}" for i in range(20)]; S["산업"] = S["섹터"]
    G = {k: S.groupby(k)[[*LB, "지속"]].mean() for k in ("섹터", "산업")}
    return P, S, G


def test_snapshot_is_written_once(day):
    P, S, G = day
    assert T.save("kr", P.index[0], G, S) and not T.save("kr", P.index[0], G, S.assign(일=0.0))
    assert T.read(T.files("kr")[0]).query("단위=='종목'")["일"].abs().sum() > 0 and T.known("kr") == set(P.columns)


def test_score_uses_only_matured_periods(day):
    P, S, G = day; T.save("kr", P.index[0], G, S); r = T.score("kr", P)
    top = ((1 + np.linspace(-.01, .01, 20)) ** 5 - 1)
    assert r["표"]["종목"]["주"][1] == pytest.approx(top[-4:].mean() - top.mean(), abs=1e-5) and r["표"]["종목"]["주"][2] == 1
    assert r["표"]["종목"]["월"] is None and r["표"]["섹터"]["일"][0] == 1
    assert T.score("kr", P.iloc[:2])["표"]["종목"]["일"] is None


def test_lost_price_is_counted(day):
    P, S, G = day; T.save("kr", P.index[0], G, S)
    assert T.score("kr", P.drop(columns=P.columns[0]))["누락"] == 2      # 일·주 두 기간


def test_unfinished_day_is_dropped():
    x = {"adj": pd.DataFrame({"a": [1, 2]}, pd.to_datetime(["2026-12-23", "2026-12-24"]))}
    assert len(drop_open_day(x, "us", pd.Timestamp("2026-12-24 12:00", tz="America/New_York"))["adj"]) == 1
    assert len(drop_open_day(x, "us", pd.Timestamp("2026-12-24 17:43", tz="America/New_York"))["adj"]) == 2
