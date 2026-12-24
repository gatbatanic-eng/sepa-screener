"""1단계 회귀 테스트 (네트워크 없이 합성 자료로 실행).

실행:  python -m pytest index_compass/tests -q
"""
from __future__ import annotations

import json
import os

import numpy as np
import pandas as pd
import pytest

import index_compass  # noqa: F401  (봉인 차단 장치 설치)
from index_compass import audit, calendars as C, cash, collect, guard, settings, sources


@pytest.fixture()
def tmp_root(tmp_path, monkeypatch):
    """data/·reports/ 를 임시 폴더로 돌린다(실제 자료를 건드리지 않음)."""
    monkeypatch.setattr(settings, "ROOT", tmp_path)
    monkeypatch.setattr(audit, "OUT_DIR", tmp_path / "reports" / "stage1")
    return tmp_path


# ---------------------------------------------------------------- 봉인 차단
def test_sealed_read_blocked_everywhere(tmp_root):
    sealed = settings.path_of("sealed")
    sealed.mkdir(parents=True)
    p = sealed / "KOSPI.csv"
    pd.DataFrame({"Close": [1.0]}, index=pd.to_datetime(["2023-01-02"])).to_csv(p)  # 쓰기는 허용
    with pytest.raises(guard.SealedAccessError):
        pd.read_csv(p)
    with pytest.raises(guard.SealedAccessError):
        open(p, encoding="utf-8").read()
    with pytest.raises(guard.SealedAccessError):
        os.listdir(sealed)
    with pytest.raises(guard.SealedAccessError):
        guard.read_dev_csv("../sealed/KOSPI")
    with guard.unseal("7단계 봉인 검증 테스트"):
        assert len(pd.read_csv(p)) == 1
    with pytest.raises(guard.SealedAccessError):  # unseal 밖에서는 다시 막힘
        pd.read_csv(p)


def test_dev_file_leak_detected(tmp_root):
    d = settings.path_of("dev")
    d.mkdir(parents=True)
    pd.DataFrame({"Close": [1.0, 2.0]}, index=pd.to_datetime(["2022-12-30", "2023-01-02"])).to_csv(d / "X.csv")
    with pytest.raises(guard.DevLeakError):
        guard.read_dev_csv("X")


def test_collect_splits_at_collection(tmp_root, monkeypatch):
    idx = pd.bdate_range("2022-12-20", "2023-01-10")
    df = pd.DataFrame({"Close": np.arange(len(idx), dtype=float) + 100}, index=idx)
    monkeypatch.setattr(collect, "fetch", lambda src, sym, start: (df, {"desc": "synthetic"}))
    metas = collect.collect_one("SP500", {"role": "assets", "name": "t", "calendar": "XNYS",
                                          "sources": [{"src": "yahoo", "symbol": "^GSPC"}]}, "2022-01-01")
    m = metas[0]
    assert m["status"] == "ok" and m["last_dev_date"] == "2022-12-30"
    assert m["rows_dev"] == 9 and m["rows_sealed"] == len(idx) - 9
    dev = guard.read_dev_csv("SP500")
    assert dev.index.max() <= pd.Timestamp("2022-12-31")


def test_collect_records_failure(tmp_root, monkeypatch):
    def boom(*a):
        raise RuntimeError("network down")
    monkeypatch.setattr(collect, "fetch", boom)
    m = collect.collect_one("VIX", {"role": "signals", "sources": [{"src": "fred", "symbol": "VIXCLS"}]}, "2000-01-01")[0]
    assert m["status"] == "failed" and "network down" in m["error"]


# ---------------------------------------------------------------- 코스닥 단위
def test_substitute_collected_once(tmp_root, monkeypatch):
    df = pd.DataFrame({"Close": [1.0]}, index=pd.to_datetime(["2020-01-01"]))
    monkeypatch.setattr(collect, "fetch", lambda src, sym, start: (df, {"desc": "s"}))
    spec = {"role": "cash", "sources": [{"src": "fred", "symbol": "A"}],
            "substitute": {"src": "fred", "symbol": "B"}}
    ids = [m["file_id"] for m in collect.collect_one("KRCD91", spec, "2000-01-01")]
    assert ids == ["KRCD91", "KRCD91_SUB"]


def _kq(pre_scale):
    idx = pd.bdate_range("2004-01-15", "2004-02-05")
    close = pd.Series(450.0, index=idx)
    close[idx < "2004-01-26"] *= pre_scale
    return pd.DataFrame({"Close": close, "Open": close})


def test_unit_break_unadjusted_is_fixed():
    df, info = sources.fix_unit_break(_kq(0.1), "2004-01-26", 10)
    assert "×10" in info["unit_break"]
    assert df["Close"].max() == pytest.approx(450.0) and df["Close"].min() == pytest.approx(450.0)


def test_unit_break_already_adjusted_not_multiplied_again():
    df, info = sources.fix_unit_break(_kq(1.0), "2004-01-26", 10)
    assert "이미 소급" in info["unit_break"]
    assert df["Close"].max() == pytest.approx(450.0)  # 4500 이 되면 안 됨


def test_unit_break_ambiguous_flagged():
    _, info = sources.fix_unit_break(_kq(0.5), "2004-01-26", 10)
    assert "판단 불가" in info["unit_break"]


# ---------------------------------------------------------------- 시간 정렬
def kst(s):
    return pd.Timestamp(s, tz="Asia/Seoul").tz_convert("UTC")


def test_us_friday_handled_on_korean_saturday():
    assert C.us_decision_utc("2022-03-04") == kst("2022-03-05 07:00")


def test_us_close_dst_and_early_close():
    c = C.close_times_utc("XNYS", ["2022-07-15", "2022-01-14", "2022-11-25"])
    assert c.iloc[0] == kst("2022-07-16 05:00")  # 여름 16:00 EDT
    assert c.iloc[1] == kst("2022-01-15 06:00")  # 겨울 16:00 EST
    assert c.iloc[2] == kst("2022-11-26 03:00")  # 추수감사절 다음날 13:00 조기 폐장


def _series(cal, start, end):
    d = C.sessions(cal, start, end)
    return pd.Series(np.arange(len(d), dtype=float), index=d), C.close_times_utc(cal, d)


def test_kr_decision_uses_last_closed_us_session():
    v, av = _series("XNYS", "2022-02-25", "2022-03-10")
    _, d = C.asof(v, av, C.kr_decision_utc("2022-03-07"))  # 월 20시 KST → 미 금요일 장까지
    assert d == pd.Timestamp("2022-03-04")
    _, d = C.asof(v, av, C.kr_decision_utc("2022-07-05"))  # 미 7/4 휴장
    v2, av2 = _series("XNYS", "2022-06-25", "2022-07-10")
    _, d = C.asof(v2, av2, C.kr_decision_utc("2022-07-05"))
    assert d == pd.Timestamp("2022-07-01")


def test_us_decision_uses_korean_close_same_day_and_holidays():
    v, av = _series("XKRX", "2022-09-01", "2022-09-20")
    _, d = C.asof(v, av, C.us_decision_utc("2022-09-07"))
    assert d == pd.Timestamp("2022-09-07")  # 한국 t일 종가 허용
    _, d = C.asof(v, av, C.us_decision_utc("2022-09-12"))  # 추석 연휴(9/9~9/12) 한국 휴장
    assert d == pd.Timestamp("2022-09-08")


def test_close_boundary_minute():
    v, av = _series("XNYS", "2022-03-01", "2022-03-04")
    _, d = C.asof(v, av, kst("2022-03-04 05:59"))  # 3/3 마감 = 3/4 06:00 KST 직전
    assert d == pd.Timestamp("2022-03-02")
    _, d = C.asof(v, av, kst("2022-03-04 06:00"))
    assert d == pd.Timestamp("2022-03-03")


def test_future_changes_do_not_change_past_asof():
    v, av = _series("XNYS", "2020-01-01", "2020-06-30")
    t = C.kr_decision_utc("2020-03-17")
    before = C.asof(v, av, t)
    v2 = v.copy()
    v2[v2.index > pd.Timestamp("2020-03-16")] = -999.0   # 미래 값 변경
    v3 = v[v.index <= pd.Timestamp("2020-03-20")]         # 미래 값 삭제
    assert C.asof(v2, av, t) == before
    assert C.asof(v3, av.reindex(v3.index), t) == before


def test_decision_time_independent_of_run_time(monkeypatch):
    a = C.kr_decision_utc("2021-05-03")
    monkeypatch.setattr(pd.Timestamp, "now", classmethod(lambda cls, tz=None: pd.Timestamp("2030-01-01", tz="UTC")))
    assert C.kr_decision_utc("2021-05-03") == a  # 배치가 늦게 돌아도 원래 판단 시각


def test_lagged_publication():
    av = C.lagged_available_utc(["2022-03-04", "2022-10-10"], "XNYS", 1, "16:30", "America/New_York")
    assert av.iloc[0] == pd.Timestamp("2022-03-07 16:30", tz="America/New_York").tz_convert("UTC")
    assert av.iloc[1] == pd.Timestamp("2022-10-11 16:30", tz="America/New_York").tz_convert("UTC")


# ---------------------------------------------------------------- 현금
def test_discount_to_bey():
    assert cash.discount_to_bey(pd.Series([5.0])).iloc[0] == pytest.approx(100 * 365 * 0.05 / (360 - 0.05 * 91))


def test_cash_accrues_calendar_days_including_weekend():
    sess = C.sessions("XNYS", "2022-03-03", "2022-03-08")  # 목 금 월 화
    r = pd.Series(3.65, index=sess)
    g = cash.daily_growth(r, sess)
    assert np.isnan(g.iloc[0])
    assert g.loc["2022-03-07"] == pytest.approx(0.0365 * 3 / 365)  # 금→월 3일
    assert g.loc["2022-03-08"] == pytest.approx(0.0365 * 1 / 365)


def test_cash_not_filled_when_stale():
    sess = C.sessions("XNYS", "2022-03-01", "2022-04-29")
    r = pd.Series([2.0], index=[pd.Timestamp("2022-03-01")])
    g = cash.daily_growth(r, sess, max_stale_days=10)
    assert g.loc["2022-04-29"] != g.loc["2022-04-29"]  # NaN — 0으로 채우지 않음


# ---------------------------------------------------------------- 감사 끝단
def _write_dev(fid, df, meta):
    d = settings.path_of("dev"); d.mkdir(parents=True, exist_ok=True)
    m = settings.path_of("meta"); m.mkdir(parents=True, exist_ok=True)
    df.to_csv(d / f"{fid}.csv")
    with open(m / f"{fid}.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)


def test_audit_end_to_end_missing_rate_and_reproducible(tmp_root):
    cfg = settings.load_config()
    rng = np.random.default_rng(0)
    for sid, spec in cfg["assets"].items():
        sess = C.sessions(spec["calendar"], "1999-01-01", "2022-12-31")
        close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(sess))))
        df = pd.DataFrame({"Open": close, "Close": close, "AdjClose": close}, index=sess)
        if sid == "KOSPI":
            df = df.drop(df.index[1000:1030])            # 30일 결측
        if sid == "SP500":
            df = pd.concat([df, df.iloc[[3000]]]).sort_index()  # 중복 1행
        _write_dev(sid, df, {"file_id": sid, "series": sid, "primary": True, "status": "ok", "src": "syn",
                             "symbol": sid, "first_date": "1999-01-04", "last_dev_date": "2022-12-30",
                             "rows_sealed": 0, "transforms": []})
    r1 = audit.run_audit(write=True)
    p = r1["prices"].set_index("자산")
    exp_kr = len(C.sessions("XKRX", "2000-01-01", "2022-12-31"))
    assert p.loc["KOSPI", "예정 거래일"] == exp_kr
    assert p.loc["KOSPI", "결측일"] == 30
    assert p.loc["KOSPI", "결측률"] == pytest.approx(30 / exp_kr, abs=1e-5)
    assert p.loc["KOSPI", "판정"] == "확인 필요"
    assert p.loc["SP500", "중복"] == 1 and p.loc["SP500", "판정"] == "확인 필요"
    assert p.loc["NASDAQ", "판정"] == "통과"
    assert not r1["stage_pass"]
    sig = r1["signals"].set_index("지표")
    assert sig.loc["US10Y", "사용 가능"] == "보류"   # 메타 없음 → 채우지 않고 보류
    r2 = audit.run_audit(write=False)
    assert r1["hashes"] == r2["hashes"]                # 같은 원자료 → 같은 표
    assert (audit.OUT_DIR / "stage1_audit.md").exists()


def test_bond_holidays_explained():
    d = pd.DatetimeIndex(["2022-10-10", "2022-11-11", "2022-10-11", "2023-11-10"])
    assert list(audit.bond_market_holidays(d)) == [True, True, False, True]
