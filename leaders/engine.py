"""순위·점수·검증 계산. 자료 수집이나 출력은 하지 않는다."""
from __future__ import annotations

import numpy as np
import pandas as pd

LB = {"일": 1, "주": 5, "월": 21, "분기": 63, "연": 252}
MIN_VAL = {"us": 1e7, "kr": 1e8}
MIN_MEMBERS = 3
PENNY = {"kr": 1000.0, "us": 5.0}                     # 원·달러. 그날 주가가 이보다 낮은 동전주는 뺀다


def clean(px, index=None):
    """빈 날은 직전 가격을 최대 5일만 잇는다(거래정지). 시장이 연 날(종목 절반 이상 가격 존재)만 남긴다."""
    a = px["adj"].where(px["adj"] > 0)
    live = a.notna().sum(axis=1); alive = a.ffill(limit=5).notna().sum(axis=1)
    a = a[live >= .5 * alive]
    v = px["val"].reindex(a.index)
    return a.ffill(limit=5), v


def bad_ticks(r, traded, market):
    """자료 오류로 볼 일수익.
    미국: 10배 초과·-95% 미만만(하루 +177% 같은 실제 급등은 남긴다).
    한국: 전날 거래가 있었는데 가격제한폭(±30%)을 크게 벗어나면 분할 미반영으로 본다. 거래정지 뒤 첫날은 +100%·-60%까지 인정한다."""
    if market == "us":
        return (r > 9) | (r < -.95)
    prev = traded.shift(1, fill_value=False)
    return (prev & ((r > .35) | (r < -.35))) | (r > 1) | (r < -.6)


def frozen(A, n=5):
    """최근 n거래일 가격이 전혀 움직이지 않은 종목(거래정지·시세 멈춤)."""
    t = A.iloc[-n - 1:]
    return t.max() == t.min()


def members(names, labels):
    """라벨 -> 종목 목록(3개 이상)."""
    s = pd.Series(labels, index=names).dropna()
    return {k: list(v.index) for k, v in s.groupby(s) if len(v) >= MIN_MEMBERS}


def group_index(ret, groups, ok):
    """그룹의 동일가중 일수익 -> 누적지수. ok: 전날까지 알 수 있는 편입·유동성 여부."""
    r = ret.where(ok.shift(1, fill_value=False))
    out = {}
    for g, m in groups.items():
        x = r[m]; out[g] = x.mean(axis=1).where(x.notna().sum(axis=1) >= MIN_MEMBERS)
    out = pd.DataFrame(out)
    first = out.notna().idxmax()
    lvl = (1 + out.fillna(0)).cumprod()
    return lvl.where(pd.DataFrame({g: lvl.index >= first[g] for g in lvl}, index=lvl.index)).where(out.ffill(limit=5).notna())


def pct(x):
    return x.rank(axis=1, pct=True)


def group_score(P):
    return sum(pct(P / P.shift(k) - 1) for k in (21, 126, 252)) / 3


def stock_parts(A, ind_score, ind_of):
    r = A.pct_change(fill_method=None)
    m = (A.shift(21) / A.shift(252) - 1) / (r.shift(21).rolling(231, min_periods=200).std() * 252 ** .5)
    hi = A / A.rolling(252, min_periods=240).max()
    ind = pd.DataFrame({s: ind_score[ind_of[s]] if ind_of.get(s) in ind_score else np.nan for s in A}, index=A.index)
    return m, hi, ind


def stock_score(A, ind_score, ind_of, ok):
    m, hi, ind = (x.where(ok) for x in stock_parts(A, ind_score, ind_of))
    s = pd.concat([pct(m).stack(), pct(hi).stack(), pct(ind).stack()], axis=1)
    s = s[s.iloc[:, :2].notna().all(axis=1)].mean(axis=1)              # 산업 점수가 없으면 나머지 둘의 평균
    return s.unstack().reindex(index=A.index, columns=A.columns)


def nw_t(x, lag):
    x = np.asarray(x, float); x = x[~np.isnan(x)]; n = len(x)
    if n < 30:
        return np.nan
    e = x - x.mean(); s = e @ e / n
    for k in range(1, min(lag, n - 1) + 1):
        s += 2 * (1 - k / (lag + 1)) * (e[k:] @ e[:-k]) / n
    return x.mean() / np.sqrt(s / n) if s > 0 else np.nan


def evaluate(sig, P, h, start, top=.2, n_top=None, step=5, ok=None, min_n=10):
    """sig(t) 상위 -> P 의 t+1..t+1+h 초과수익. 반환: 요약 dict."""
    fwd = P.shift(-1 - h) / P.shift(-1) - 1
    s = sig if ok is None else sig.where(ok)
    d = s.index[(s.index >= pd.Timestamp(start))][::step]
    S, F = s.loc[d].to_numpy(float), fwd.loc[d].to_numpy(float)
    ex, hit, ic, dd, prev, to = [], [], [], [], None, []
    for t, a, f in zip(d, S, F):
        k = ~np.isnan(a) & ~np.isnan(f)
        if k.sum() < min_n:
            continue
        idx = np.where(k)[0]; a, f = a[k], f[k]
        q = n_top or max(1, int(round(top * len(a))))
        o = np.argsort(-a, kind="stable")[:q]
        ex.append(f[o].mean() - f.mean()); hit.append((f[o] > np.median(f)).mean())
        ra, rf = pd.Series(a).rank().to_numpy(), pd.Series(f).rank().to_numpy()
        ic.append(np.corrcoef(ra, rf)[0, 1] if ra.std() and rf.std() else np.nan); dd.append(t)
        cur = set(idx[o])
        if prev is not None:
            to.append(1 - len(cur & prev) / len(cur))
        prev = cur
    ex = np.array(ex)
    if len(ex) < 60:
        return None
    m = len(ex) // 2; lag = int(np.ceil(h / step))
    return {"횟수": len(ex), "시작": dd[0].date(), "초과수익": ex.mean(), "t": nw_t(ex, lag), "앞절반": ex[:m].mean(), "뒤절반": ex[m:].mean(),
            "적중률": np.mean(hit), "IC": np.nanmean(ic), "이긴 시기 비율": (ex > 0).mean(), "5일 교체율": np.mean(to)}


GRADES = ["되돌림", "낮음", "보통", "높음"]


def grade(r, demote=False):
    if r is None or np.isnan(r["t"]):
        return "자료 부족"
    if r["t"] <= -2:
        return "되돌림"
    both = r["앞절반"] > 0 and r["뒤절반"] > 0
    g = 3 if r["t"] >= 3 and both else 2 if r["t"] >= 2 and both else 1
    return GRADES[max(1, g - 1) if demote else g]


def prepare(px, uni, market):
    """정리된 가격, 일수익, 편입·유동성 여부, 산업·섹터 사전, 오류로 뺀 일수익 개수."""
    A, V = clean(px)
    r = A.pct_change(fill_method=None)
    bad = bad_ticks(r, (V > 0) & px["adj"].reindex(A.index).notna(), market)
    r = r.mask(bad)
    first = A.notna().idxmax()
    base = pd.DataFrame({s: A.index >= first[s] for s in A}, index=A.index)
    A2 = (1 + r.fillna(0)).cumprod().where(base & A.notna())
    ok = (V.rolling(20, min_periods=15).mean() >= MIN_VAL[market]) & A2.notna()
    if market in PENNY:
        ok &= px["raw"].reindex(index=A.index, columns=A.columns).ffill(limit=5) >= PENNY[market]
    u = uni.set_index("symbol").loc[list(A)]
    add = pd.to_datetime(u["added"])
    if add.notna().any():
        ok &= pd.DataFrame({s: A.index > add[s] if pd.notna(add[s]) else True for s in A}, index=A.index)
    return A2, r, ok, u, int(bad.sum().sum())
