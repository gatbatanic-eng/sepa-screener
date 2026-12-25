"""홈 화면용 요약: 날짜별 섹터 등락, 날짜별 상위 종목, 거래대금 기준."""
import json

import numpy as np
import pandas as pd

from leaders import home


def sample(n=40, missing=False):
    ix = pd.bdate_range("2026-10-01", periods=n)
    names = [f"{i:06d}.KS" for i in range(8)]
    r = pd.DataFrame({s: 0.001 * (k + 1) for k, s in enumerate(names)}, index=ix)
    r.iloc[-2, 0] = .20                                              # 전날은 0번이 1등
    A = (1 + r).cumprod()
    if missing:
        A.iloc[:-1, 1] = np.nan                                      # 오늘 처음 가격이 생긴 종목
    u = pd.DataFrame({"name": [f"이름{i}" for i in range(8)], "sector": ["가"] * 4 + ["나"] * 3 + [None], "industry": ["은행"] * 7 + [None]}, index=names)
    g = pd.DataFrame({"가": A[names[:4]].mean(axis=1), "나": A[names[4:7]].mean(axis=1)})
    V = pd.DataFrame(1e10, index=ix, columns=names); V[names[6]] = 1e9    # 6번은 거래대금 미달
    return A, g, pd.DataFrame(True, index=ix, columns=names), V, u


def test_sector_daily_flow_and_periods():
    A, g, ok, V, u = sample(); H = home.market("kr", A, g, ok, V, u)
    assert len(H["dates"]) == 10 and H["date"] == H["dates"][-1] == str(A.index[-1].date())
    x = H["sectors"]["가"]
    assert len(x["d"]) == 10 and x["n"] == 4
    assert x["d"][-1] == round((g["가"].iloc[-1] / g["가"].iloc[-2] - 1) * 100, 2)
    assert x["w"] == round((g["가"].iloc[-1] / g["가"].iloc[-6] - 1) * 100, 2)
    assert x["m"] == round((g["가"].iloc[-1] / g["가"].iloc[-22] - 1) * 100, 2)


def test_stocks_by_day_and_liquidity():
    A, g, ok, V, u = sample(); H = home.market("kr", A, g, ok, V, u)
    assert [x[0] for x in H["now"]][:2] == ["000007", "000005"]       # 거래대금 미달(000006)은 빠진다
    assert H["now"][0][:4] == ["000007", "이름7", "미분류", "미분류"]
    assert H["now"][0][7] == 100                                      # 억원
    y = H["days"][H["dates"][-2]]
    assert y[0][0] == "000000" and y[0][4] == 20.0
    assert H["dates"][-1] not in H["days"]                            # 오늘은 now 하나로만 싣는다


def test_missing_history_is_null_not_nan():
    A, g, ok, V, u = sample(missing=True); H = home.market("kr", A, g, ok, V, u)
    json.dumps(H, allow_nan=False)
    assert "000001" not in [x[0] for x in H["now"]]                   # 하루 등락을 모르면 싣지 않는다


def test_past_day_keeps_top_ten_and_five_per_sector():
    ix = pd.bdate_range("2026-10-01", periods=40); names = [f"S{i}" for i in range(30)]
    A = (1 + pd.DataFrame({s: .001 * (30 - i) for i, s in enumerate(names)}, index=ix)).cumprod()
    u = pd.DataFrame({"name": names, "sector": ["가"] * 15 + ["나"] * 15, "industry": "x"}, index=names)
    g = pd.DataFrame({"가": A[names[:15]].mean(axis=1), "나": A[names[15:]].mean(axis=1)})
    H = home.market("us", A, g, A.notna(), pd.DataFrame(1e8, index=ix, columns=names), u)
    assert [x[0] for x in H["days"][H["dates"][0]]] == names[:10] + names[15:20]
    assert len(H["now"]) == 30
