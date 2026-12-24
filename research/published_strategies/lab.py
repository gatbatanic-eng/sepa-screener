"""공개 전략 비교 엔진. 실행: python -m research.published_strategies.lab [--fetch]"""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
END = "2022-12-31"           # 이 뒤 자료는 요청하지 않는다
START = "2003-08-01"
COST = 0.001
TICK = {"US": "VFINX", "INTL": "VGTSX", "EM": "VEIEX", "SMALL": "NAESX", "REIT": "VGSIX", "COMM": "PCRIX", "LTB": "VUSTX",
        "ITB": "VFITX", "AGG": "VBMFX", "TIPS": "VIPSX", "GOLDF": "GC=F", "GLD": "GLD", "VBINX": "VBINX", "AQMIX": "AQMIX",
        "MTUM": "MTUM", "USMV": "USMV", "VTV": "VTV"}
PUB = {"GTAA5": "2007-03-01", "SMA10": "2007-03-01", "GEM": "2014-12-01", "HAA": "2023-03-01", "VOLM": "2017-09-01",
       "PERM": "1988-01-01", "AWP": "2014-12-01", "RP": "2010-06-01"}
TACTICAL = ["GTAA5", "SMA10", "GEM", "HAA", "VOLM"]


# ---------------------------------------------------------------- 자료
def fetch():
    import requests
    DATA.mkdir(exist_ok=True)

    def one(kv):
        k, s = kv
        u = (f"https://query2.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(s)}?period1=0"
             f"&period2={int(pd.Timestamp(END).timestamp())}&interval=1d&includeAdjustedClose=true")
        j = requests.get(u, headers={"User-Agent": "Mozilla/5.0 AppleWebKit/537.36"}, timeout=60).json()["chart"]["result"][0]
        t = pd.to_datetime(j["timestamp"], unit="s", utc=True).tz_convert(j["meta"]["exchangeTimezoneName"]).tz_localize(None).normalize()
        x = pd.Series(j["indicators"]["adjclose"][0]["adjclose"], index=t, name="p", dtype=float).dropna()
        x = x[~x.index.duplicated(keep="last")]
        assert x.index.max() < pd.Timestamp(END)
        x.to_csv(DATA / f"{k}.csv", index_label="Date")
        return k, len(x), x.index[0].date(), x.index[-1].date()
    with ThreadPoolExecutor(4) as ex:
        for r in ex.map(one, TICK.items()):
            print(*r)


def load():
    """달력 거래일의 총수익 가격과 현금 일수익. 빈 날은 직전 가격(최대 3일)을 쓰고 개수를 센다."""
    from index_compass import cash as C
    from index_compass.calendars import sessions
    from index_compass.guard import read_dev_csv
    s = sessions("XNYS", "1990-01-02", END)
    raw = {k: pd.read_csv(DATA / f"{k}.csv", index_col=0, parse_dates=True)["p"] for k in TICK}
    P = pd.DataFrame({k: v.reindex(s) for k, v in raw.items()})
    gaps = {k: int(P[k].loc[P[k].first_valid_index():].isna().sum()) for k in P}
    P = P.ffill(limit=3)
    r = P["GOLDF"].pct_change(fill_method=None)
    r2 = P["GLD"].pct_change(fill_method=None)
    g = r2.where(r2.notna(), r)                       # GLD 상장 전만 금 선물
    P["GOLD"] = (1 + g.loc[P["GOLDF"].first_valid_index():].fillna(0)).cumprod()
    cr = C.daily_growth(C.discount_to_bey(read_dev_csv("US3M")["Close"].dropna()), s)
    P["CASH"] = (1 + cr.fillna(0)).cumprod()
    fx = read_dev_csv("USDKRW")["Close"].reindex(s).ffill(limit=5)
    return P.drop(columns=["GOLDF", "GLD"]), cr, fx, gaps


# ---------------------------------------------------------------- 신호 도구(판단일까지의 자료만)
def decision_days(idx, offset=0):
    """달력상 월말 거래일(+offset 거래일)."""
    last = pd.Series(range(len(idx)), index=idx).groupby([idx.year, idx.month]).max().to_numpy() + offset
    return idx[last[last < len(idx) - 1]]


def at(p, d, months):
    """d 의 months 개월 전 가격. d 가 월말 거래일이면 원문대로 월말 종가, 아니면(판단일을 미룬 시험) 같은 날짜."""
    if months:
        i = p.index.get_loc(d)
        month_end = i + 1 < len(p) and p.index[i + 1].month != d.month
        q = p.loc[:(d.to_period("M") - months).end_time if month_end else d - pd.DateOffset(months=months)]
    else:
        q = p.loc[:d]
    return q.iloc[-1] if len(q) else np.nan


def ret(p, d, m):
    return at(p, d, 0) / at(p, d, m) - 1


def sma_up(p, d, n=10):
    return at(p, d, 0) > np.mean([at(p, d, k) for k in range(n)])


def m13612(p, d):
    return np.mean([ret(p, d, m) for m in (1, 3, 6, 12)])


def weights(name, P, d):
    if name == "BH":
        return {"US": 1.0}
    if name == "6040":
        return {"US": .6, "AGG": .4}
    if name == "PERM":
        return {"US": .25, "LTB": .25, "GOLD": .25}
    if name == "AWP":
        return {"US": .30, "LTB": .40, "ITB": .15, "GOLD": .075, "COMM": .075}
    if name == "GTAA5":
        return {a: .2 for a in ("US", "INTL", "ITB", "COMM", "REIT") if sma_up(P[a], d)}
    if name == "SMA10":
        return {"US": 1.0} if sma_up(P["US"], d) else {}
    if name == "GEM":
        us = ret(P["US"], d, 12)
        if us > ret(P["CASH"], d, 12):
            return {"US" if us >= ret(P["INTL"], d, 12) else "INTL": 1.0}
        return {"AGG": 1.0}
    if name == "HAA":
        safe = "ITB" if m13612(P["ITB"], d) > m13612(P["CASH"], d) else None
        if m13612(P["TIPS"], d) <= 0:
            return {safe: 1.0} if safe else {}
        m = {a: m13612(P[a], d) for a in ("US", "SMALL", "INTL", "EM", "REIT", "COMM", "ITB", "LTB")}
        w = {}
        for a in sorted(m, key=m.get, reverse=True)[:4]:
            a = a if m[a] > 0 else safe
            if a:
                w[a] = w.get(a, 0) + .25
        return w
    if name == "VOLM":
        r = P["US"].loc[:d].pct_change(fill_method=None).dropna()
        v = r.pow(2).rolling(21).mean().dropna()
        return {"US": float(min(1.0, v.mean() / v.iloc[-1]))}
    if name == "RP":
        A = ["US", "LTB", "GOLD", "COMM"]
        iv = 1 / P[A].loc[:d].pct_change(fill_method=None).iloc[-252:].std()
        return (iv / iv.sum()).to_dict()
    raise ValueError(name)


ANNUAL = {"PERM", "AWP"}


def targets(name, P, start, offset=0):
    dd = decision_days(P.index, offset)
    dd = dd[dd >= dd[dd < pd.Timestamp(start)][-1]]
    if name == "BH":
        dd = dd[:1]
    elif name in ANNUAL:                               # 첫 진입 후 매년 12월 말 판단
        dd = dd[[i == 0 or (P.index[P.index.get_loc(d) - offset].month == 12) for i, d in enumerate(dd)]]
    return {d: weights(name, P, d) for d in dd}


# ---------------------------------------------------------------- 계좌
def account(P, cash_ret, tg, start, end=None, cost=COST):
    """판단일 다음 거래일 종가에 체결. 비용 = 자산별 |실제-목표| 합 x 편도 비용. 첫 진입 비용 포함."""
    cols = sorted({a for w in tg.values() for a in w})
    idx = P.index
    ex = {idx[idx.get_loc(d) + 1]: np.array([w.get(a, 0.0) for a in cols]) for d, w in tg.items()}
    first = min(ex)
    days = idx[(idx >= first) & (idx <= pd.Timestamp(end or idx[-1]))]
    R = P[cols].pct_change(fill_method=None).reindex(days).to_numpy()
    c = cash_ret.reindex(days).to_numpy()
    w = np.zeros(len(cols)); nav = 1.0; N, W, T = [], [], []
    for i, d in enumerate(days):
        if i:
            held = w > 0
            if np.isnan(c[i]) or np.isnan(R[i][held]).any():
                raise ValueError(f"{d.date()} 수익률 결측")
            g = np.where(held, w * np.where(held, R[i], 0), 0).sum() + (1 - w.sum()) * c[i]
            w = np.where(held, w * (1 + np.where(held, R[i], 0)), 0) / (1 + g)
            nav *= 1 + g
        t = 0.0
        if d in ex:
            t = float(np.abs(ex[d] - w).sum()); nav *= 1 - t * cost; w = ex[d].copy()
        N.append(nav); W.append(w); T.append(t)
    return pd.Series(N, days), pd.DataFrame(W, days, cols), pd.Series(T, days)


def stats(nav, cr, turn=None):
    r = nav.pct_change().dropna(); e = r - cr.reindex(r.index)
    y = (nav.index[-1] - nav.index[0]).days / 365.25
    yr = nav.resample("YE").last(); yr = (yr / yr.shift(1).fillna(nav.iloc[0]) - 1)
    o = {"CAGR": (nav.iloc[-1] / nav.iloc[0]) ** (1 / y) - 1, "변동성": r.std() * 252 ** .5, "샤프": e.mean() / e.std() * 252 ** .5,
         "최대낙폭": (nav / nav.cummax() - 1).min(), "최악의 해": yr.min()}
    if turn is not None:
        o["연 회전율"] = turn.iloc[1:].sum() / y
    return o


def boot(a, b, cr, n=2000, block=63, seed=0):
    """짝지은 순환 블록 재표집: 샤프(a)-샤프(b) 95% 구간."""
    x = pd.concat([a.pct_change(), b.pct_change()], axis=1).dropna()
    x = x.sub(cr.reindex(x.index), axis=0).to_numpy(); T = len(x); rng = np.random.default_rng(seed); out = []
    k = int(np.ceil(T / block))
    for _ in range(n):
        i = ((rng.integers(0, T, k)[:, None] + np.arange(block)) % T).ravel()[:T]
        y = x[i]; s = y.mean(0) / y.std(0) * 252 ** .5
        out.append(s[0] - s[1])
    return np.percentile(out, [2.5, 97.5])


def verdict(a, b, c):
    """c=None 은 발표 후 자료 5년 미만."""
    if not (a and b) or (c is not None and not c):
        return "탈락"
    return "보류" if c is None else "통과"


def cut(nav, start):
    return nav[nav.index >= pd.Timestamp(start)]


def run():
    P, cr, fx, gaps = load()
    names = list(PUB)
    acc = {n: account(P, cr, targets(n, P, START), START) for n in ["BH", "6040"] + names}
    base = acc["6040"][0]; b = stats(cut(base, START), cr)
    rows, post, twin = [], [], []
    for n, (nav, W, T) in acc.items():
        s = stats(cut(nav, START), cr, cut(T, START))
        s2 = stats(cut(account(P, cr, targets(n, P, START), START, cost=.002)[0], START), cr)
        off = [stats(cut(account(P, cr, targets(n, P, START, k), START)[0], START), cr) for k in (5, 10, 15)] if n != "BH" else []
        row = {"전략": n, **s, "평균 위험자산 비중": cut(W, START).sum(axis=1).mean(), "샤프(비용0.2%)": s2["샤프"]}
        if off:
            row["판단일 바꿨을 때 샤프"] = f"{min(o['샤프'] for o in off):.2f}~{max(o['샤프'] for o in off):.2f}"
            row["판단일 바꿨을 때 낙폭"] = f"{min(o['최대낙폭'] for o in off):.2f}~{max(o['최대낙폭'] for o in off):.2f}"
        k = cut(nav, START) * fx.reindex(cut(nav, START).index)
        row["원화 CAGR"], row["원화 낙폭"] = stats(k, cr)["CAGR"], stats(k, cr)["최대낙폭"]
        if n in PUB:
            lo, hi = boot(cut(nav, START), cut(base, START), cr)
            row["샤프차 95%구간"] = f"{lo:+.2f}~{hi:+.2f}"
            A = s["샤프"] > b["샤프"] and s["최대낙폭"] > b["최대낙폭"]
            B = True
            if n in TACTICAL:
                aw = cut(W, START).mean().to_dict()
                tn = account(P, cr, {d: aw for d in targets("6040", P, START)}, START)[0]
                ts = stats(cut(tn, START), cr); B = s["샤프"] > ts["샤프"]
                twin.append({"전략": n, "평균 비중": " ".join(f"{a}{v:.0%}" for a, v in aw.items()), "전략 샤프": s["샤프"], "쌍둥이 샤프": ts["샤프"],
                             "전략 CAGR": s["CAGR"], "쌍둥이 CAGR": ts["CAGR"], "전략 낙폭": s["최대낙폭"], "쌍둥이 낙폭": ts["최대낙폭"]})
            p0 = max(pd.Timestamp(PUB[n]), pd.Timestamp(START)); yrs = (P.index[-1] - p0).days / 365.25; C = None
            if yrs >= 1:
                ps, pb = stats(cut(nav, p0), cr), stats(cut(base, p0), cr)
                if yrs >= 5:
                    C = ps["샤프"] > pb["샤프"] and ps["최대낙폭"] > pb["최대낙폭"]
                post.append({"전략": n, "시작": p0.date(), "년": yrs, "샤프": ps["샤프"], "6040 샤프": pb["샤프"], "CAGR": ps["CAGR"],
                             "6040 CAGR": pb["CAGR"], "낙폭": ps["최대낙폭"], "6040 낙폭": pb["최대낙폭"]})
            row.update({"a": A, "b": B if n in TACTICAL else "-", "c": "자료 부족" if C is None else C,
                        "판정": verdict(A, B, C)})
        rows.append(row)
    ann = pd.DataFrame({n: (lambda y: y / y.shift(1) - 1)(a[0].resample("YE").last()) for n, a in acc.items()}).dropna()
    ann.index = ann.index.year
    # 참고 1: 자료가 허락하는 가장 긴 구간(닷컴 붕괴 포함)
    longs = []
    for n, st in (("BH", "1998-01-01"), ("6040", "1998-01-01"), ("SMA10", "1998-01-01"), ("GEM", "1998-01-01"), ("VOLM", "1998-01-01"),
                  ("PERM", "2001-01-01"), ("BH", "2001-01-01"), ("6040", "2001-01-01")):
        nav = cut(account(P, cr, targets(n, P, st), st)[0], st); longs.append({"시작": st, "전략": n, **stats(nav, cr)})
    # 참고 2: 실제 운용 상품
    real = []
    m = decision_days(P.index)
    for st, d in (("2010-03-01", {"6040": {"US": .6, "AGG": .4}, "6040 80%+추세추종 펀드(AQMIX) 20%": {"US": .48, "AGG": .32, "AQMIX": .2}, "AQMIX": {"AQMIX": 1.}}),
                  ("2013-05-01", {"S&P 500": {"US": 1.}, "모멘텀 MTUM": {"MTUM": 1.}, "저변동 USMV": {"USMV": 1.}, "가치 VTV": {"VTV": 1.}})):
        dd = m[m >= m[m < pd.Timestamp(st)][-1]]
        for k, w in d.items():
            real.append({"시작": st, "상품": k, **stats(cut(account(P, cr, {x: w for x in dd}, st)[0], st), cr)})
    chk = pd.concat([base.pct_change(), P["VBINX"].pct_change(fill_method=None).reindex(base.index)], axis=1).loc[START:].dropna()
    print("빈 날:", {k: v for k, v in gaps.items() if v}, "| 6040과 실제 밸런스드펀드 상관", round(chk.corr().iloc[0, 1], 4),
          "| 펀드 CAGR", round(stats(P["VBINX"].loc[START:], cr)["CAGR"], 4))
    R = {"results": pd.DataFrame(rows), "static_twin": pd.DataFrame(twin), "post_publication": pd.DataFrame(post),
         "annual": ann.reset_index(names="연도"), "longer": pd.DataFrame(longs), "real_products": pd.DataFrame(real)}
    (HERE / "results").mkdir(exist_ok=True)
    for k, v in R.items():
        v.to_csv(HERE / "results" / f"{k}.csv", index=False, encoding="utf-8-sig", float_format="%.5g")
    return R


if __name__ == "__main__":
    if "--fetch" in sys.argv:
        fetch()
    else:
        pd.set_option("display.width", 280, "display.max_columns", 40)
        for k, v in run().items():
            print(f"\n[{k}]\n{v.round(3).to_string(index=False)}")
