"""20일선 눌림목 백테스트. 규칙은 README.md. 사용: python backtest.py <prices.pkl 폴더> [결과 폴더]"""
import sys
from pathlib import Path
import numpy as np
import pandas as pd

COST, HS = 0.005, (5, 10, 20)
START, END = pd.Timestamp("2026-09-25"), pd.Timestamp("2026-12-24")


def signals(d):
    c, h, l, v = d.close, d.high, d.low, d.volume
    m20, m60 = c.rolling(20).mean(), c.rolling(60).mean()
    s = pd.DataFrame(index=d.index)
    s["m20"] = m20
    s["trend"] = (m20 > m60) & (m20 > m20.shift(5)) & (m60 > m60.shift(5)) & (c > m60)
    s["sig"] = s.trend & (h.rolling(20).max() >= m20 * 1.05) & (l <= m20 * 1.01) & (c >= m20) & (v > 0)
    s["amt20"] = (c * v).rolling(20).mean()
    return s


def outcomes(d, m20):
    """신호일 t마다 t+1 시가 진입 결과. 보유 h = 진입일을 1일째로 센 h일째 종가(t+h)."""
    o, c, l, h_, v = (d[k].to_numpy(float) for k in ("open", "close", "low", "high", "volume"))
    n, m = len(c), m20.to_numpy(float)
    r = pd.DataFrame(index=d.index)
    e = np.r_[o[1:], np.nan]
    pc = c
    locked = np.r_[(h_[1:] == l[1:]) & (o[1:] >= pc[:-1] * 1.29), False]        # 상한가로만 거래된 날은 못 산다
    e[np.r_[v[1:] <= 0, True] | locked] = np.nan
    r["entry"] = e
    for k in HS:
        x = np.full(n, np.nan); x[:n - k] = c[k:]
        r[f"r{k}"] = x / e - 1 - COST
        r[f"c{k}"] = x / c - 1 - COST
    r["mtm"] = c[-1] / e - 1 - COST
    st, days = np.full(n, np.nan), np.full(n, np.nan)
    brk = c < m * 0.97
    for t in range(n - 20):                    # 20거래일이 다 지난 신호만(손절된 것만 먼저 세면 성적이 나쁘게 치우친다)
        if not e[t] > 0: continue
        for j in range(t + 1, t + 21):
            if j >= n: break
            if j == t + 20: st[t], days[t] = c[j] / e[t] - 1 - COST, 20; break
            if brk[j]:
                q = next((q for q in range(j + 1, n) if v[q] > 0), None)
                if q is not None: st[t], days[t] = o[q] / e[t] - 1 - COST, q - t
                break
    r["stop"], r["stop_days"] = st, days
    return r


def thin(sig, gap=10):
    out, last = np.zeros(len(sig), bool), -99
    for i in np.flatnonzero(sig.to_numpy()):
        if i - last > gap: out[i] = True; last = i
    return out


def build(folder):
    x = pd.read_pickle(Path(folder) / "prices.pkl")
    cal = x["prices"]["^KS11"].index.union(x["prices"]["005930.KS"].index)
    rows, odd = [], []
    for r in x["universe"].itertuples():
        d = x["prices"].get(r.Code + (".KS" if r.mkt == "KOSPI" else ".KQ"))
        if d is None or len(d) < 70: continue
        d = d[(d[["open", "high", "low", "close"]] > 0).all(axis=1)]
        w = d.close.pct_change().abs() > 0.305                                  # 가격제한폭을 넘는 단절(감자·병합 미반영, 정리매매 등)
        near = w.rolling(81, min_periods=1).max().shift(-20)                      # 신호 60일 전~20일 뒤에 단절이 있으면 뺀다
        near = near.fillna(w[::-1].rolling(20, min_periods=1).max()[::-1]).astype(bool) | w.rolling(60, min_periods=1).max().astype(bool)
        s = signals(d)
        s["pick"] = thin(s.sig)
        hit = s.pick & near & (s.index >= START)
        odd += [(r.Code, r.Name, str(a.date())) for a in s.index[hit]]
        f = s.join(outcomes(d, s.m20)).join(d[["close", "volume"]])
        f = f[(f.index >= "2025-09-01") & f.m20.notna() & (f.volume > 0) & ~near]
        f.insert(0, "code", r.Code); f.insert(1, "name", r.Name); f.insert(2, "mkt", r.mkt)
        rows.append(f)
    p = pd.concat(rows).rename_axis("date").reset_index()
    return p, odd, x


def ci(t, col, n=3000):
    """신호일별 합계를 보유 기간 길이의 연속 블록으로 다시 뽑은 평균의 95% 구간."""
    block = {"5": 5, "10": 10}.get(col[1:], 20)
    g = t.groupby("date")[col].agg(["sum", "count"]).to_numpy(float)
    if len(g) < block * 2: return np.nan, np.nan
    rng = np.random.default_rng(0); k = -(-len(g) // block)
    i = (rng.integers(0, len(g), (n, k))[:, :, None] + np.arange(block)).reshape(n, -1)[:, :len(g)] % len(g)
    return tuple(np.percentile(g[i, 0].sum(1) / g[i, 1].sum(1), [2.5, 97.5]))


def table(t, cols):
    out = []
    for col in cols:
        q = t[t[col].notna()]
        if q.empty: continue
        lo, hi = ci(q, "x_" + col)
        w, l = q[col][q[col] > 0], q[col][q[col] <= 0]
        out.append({"보유": col, "건수": len(q), "종목수": q.code.nunique(), "승률%": (q[col] > 0).mean() * 100, "평균%": q[col].mean() * 100,
                    "중앙값%": q[col].median() * 100, "평균익%": w.mean() * 100, "평균손%": l.mean() * 100, "시장%": q["b_" + col].mean() * 100,
                    "초과%p": q["x_" + col].mean() * 100, "초과95%": f"{lo*100:+.1f}~{hi*100:+.1f}"})
    return pd.DataFrame(out).round(2)


def main():
    p, odd, x = build(sys.argv[1])
    cols = [f"r{k}" for k in HS] + ["stop", "mtm"] + [f"c{k}" for k in HS]
    b = p.groupby(["date", "mkt"])[cols].mean().add_prefix("b_")
    p = p.join(b, on=["date", "mkt"])
    for c in cols: p["x_" + c] = p[c] - p["b_" + c]
    t = p[p.pick & p.date.between(START, END)].copy()
    pd.set_option("display.width", 220); pd.set_option("display.max_columns", 30); pd.set_option("display.unicode.east_asian_width", True)
    print("가격 단절로 뺀 신호", odd)
    print("신호", len(t), "종목", t.code.nunique(), "진입 불가/대기", t.entry.isna().sum())
    show = lambda n, q, c=cols: print(f"\n## {n}\n" + table(q, c).to_string(index=False))
    show("전체", t)
    main_c = ["r5", "r10", "r20", "stop"]
    for m in ("KOSPI", "KOSDAQ"): show(m, t[t.mkt == m], main_c)
    show("거래대금 10억 이상", t[t.amt20 >= 1e9], main_c); show("거래대금 100억 이상", t[t.amt20 >= 1e10], main_c)
    for m, q in t.groupby(t.date.dt.strftime("%Y-%m")): show(m, q, main_c)
    tr = p[p.trend & p.date.between(START, END)]; show("비교: 상승추세 종목 아무 날이나", tr, main_c)
    q0 = [("2025-09-25", "2025-12-24"), ("2025-12-25", "2026-03-24"), ("2026-03-25", "2026-06-24"), ("2026-06-25", "2026-09-24")]
    for a, z in q0: show(f"이전 구간 {a}~{z}", p[p.pick & p.date.between(a, z)], main_c)
    if len(sys.argv) > 2:
        k = t.sort_values(["date", "code"])
        o = pd.DataFrame({"신호일": k.date.dt.date, "종목코드": k.code, "종목명": k.name, "시장": k.mkt, "신호일종가": k.close, "20일선": k.m20.round(1),
                          "20일평균거래대금_억": (k.amt20 / 1e8).round(1), "진입가_다음날시가": k.entry})
        for c, n in zip(["r5", "r10", "r20", "stop", "mtm"], ["5일%", "10일%", "20일%", "손절형%", "1224평가%"]): o[n] = (k[c] * 100).round(2)
        o["손절형_보유일"] = k.stop_days
        o.to_csv(Path(sys.argv[2]) / "trades.csv", index=False, encoding="utf-8-sig")
    t.to_pickle(Path(sys.argv[1]) / "t.pkl")


if __name__ == "__main__": main()
