"""한 번만 돌리는 검증: 초기 테마 신호를 바로 쓰는 것과 며칠 기다리는 것 비교. (python -m theme_lab.wait_test)
규칙은 2027-01-01, 이 결과를 보기 전에 고정했다. 과거 외국인·기관 수급이 없어 시황판 규칙에서 수급 조건을 빼고 거래 비중 조건만 쓴 '가격판'이다.
신호 ON: 테마 평균 - 전체 평균(%p)이 60일 <= 10, 20일 >= 3, 5일 >= 3, 그리고 5일 거래 비중이 직전 20~80일 평균의 1.3배 이상. 대상 종목 4개 이상 테마.
새 신호: 앞선 20거래일 동안 ON이 없던 테마가 ON이 된 날(t).
  NOW 바로: t / W3·W5: t+3·t+5까지 매일 ON이면 그날 / LATE3: 생존을 따지지 않고 t+3(늦게 사는 영향만) / DROP3: 3일 안에 꺼진 것을 t에 산 경우
  STRONG 이미 강함: 20일 상승 상위 3위에 3거래일 연속(stages.RET20)으로 새로 들어온 날(앞선 20거래일 안 재진입 제외)
진입 다음 거래일 종가, 성과 5·20·60거래일, 같은 날 전체 평균 대비(%p). 지수 200일선 위·아래는 진입 판단일 기준.
사전 판정(20일): H1 기다리기 우위 = W3 - NOW 차이의 95% 하한 > 0. H2 시장 조건 = NOW의 200일선 위 - 아래 차이의 95% 하한 > 0. H3 이미 강함 우위 = STRONG - NOW 하한 > 0.
구간은 60거래일 달력 블록 부트스트랩. 한계: 생존편향, 현재 시점의 테마 분류, 수급 조건 없음."""
import json

import numpy as np
import pandas as pd

from . import stages as S
from .data import load_map, load_prices

MAX60, MIN20, MIN5, X5, MIN_N, GAP, BLOCK, NB = 10, 3, 3, 1.3, 4, 20, 60, 4000
HS = (5, 20, 60)


def run(close, tv, idx, label):
    d = S.prepare(close, tv, idx, "kr")
    label = label.where(label != S.NO_THEME, "").reindex(d["px"].columns).fillna("")
    ok = d["valid"] & d["ret20"].notna()
    px = d["px"].ffill()
    ret = {n: ((px / px.shift(n) - 1) * 100).where(ok) for n in (60, 20, 5)}
    lab = label.to_numpy()
    names = sorted(x for x in set(lab) if x)
    n = S._by(ok.astype(float), lab, names, "nansum")
    rel = {k: S._by(v, lab, names, "nanmean").sub(v.mean(axis=1), axis=0) for k, v in ret.items()}
    share = S._by(tv.where(ok), lab, names, "nansum").div(tv.where(ok).sum(axis=1), axis=0)
    x5 = share.rolling(5).mean() / share.shift(20).rolling(60, min_periods=40).mean()
    on = ((rel[60] <= MAX60) & (rel[20] >= MIN20) & (rel[5] >= MIN5) & (x5 >= X5) & (n >= MIN_N)).to_numpy()
    start = int(np.searchsorted(px.index, pd.Timestamp(S.EVAL_START)))
    strong = S.theme_stages(d, label)["RET20"].reindex(columns=names, fill_value=False).to_numpy(bool)
    up = (idx > idx.rolling(200).mean()).reindex(px.index).to_numpy()
    f = {}
    for h in HS:
        w = d["fwd"].get(h)
        f[h] = (S._by(w, lab, names, "nanmean").sub(w.mean(axis=1), axis=0) * 100).to_numpy()
    new = lambda a, t, j: a[t, j] and not a[max(0, t - GAP):t, j].any()
    ev = {k: [] for k in ("NOW", "W3", "W5", "LATE3", "DROP3", "STRONG")}
    T = len(px)
    surv = tot = 0
    for j in range(len(names)):
        for t in range(start, T):
            if new(strong, t, j):
                ev["STRONG"].append((t, j))
            if not new(on, t, j):
                continue
            ev["NOW"].append((t, j))
            if t + 3 < T:
                a = on[t + 1:t + 4, j].all()
                tot += 1; surv += a
                ev["LATE3"].append((t + 3, j))
                ev["W3" if a else "DROP3"].append((t + 3 if a else t, j))
            if t + 5 < T and on[t + 1:t + 6, j].all():
                ev["W5"].append((t + 5, j))
    rng = np.random.default_rng(20270101)
    blocks = int(np.ceil((T - start) / BLOCK))
    draw = rng.integers(0, blocks, (NB, blocks))

    def agg(items, h):
        s, c = np.zeros(blocks), np.zeros(blocks)
        for t, j in items:
            v = f[h][t, j]
            if np.isfinite(v):
                s[(t - start) // BLOCK] += v; c[(t - start) // BLOCK] += 1
        return s, c

    def boot(x):
        with np.errstate(all="ignore"):
            return x[0][draw].sum(1) / x[1][draw].sum(1)
    q = lambda b: [round(float(v), 2) for v in np.nanpercentile(b, [2.5, 97.5])]
    out = {"period": [str(px.index[start].date()), str(px.index[-1].date())], "stocks": close.shape[1], "themes": len(names), "survive3": [int(surv), int(tot)], "groups": {}, "tests": {}}
    for k, items in ev.items():
        for h in HS:
            for r, sel in (("all", items), ("up", [e for e in items if up[e[0]]]), ("down", [e for e in items if not up[e[0]]])):
                v = np.array([f[h][t, j] for t, j in sel]); v = v[np.isfinite(v)]
                if len(v):
                    out["groups"][f"{k}|{h}|{r}"] = {"n": len(v), "mean": round(float(v.mean()), 2), "median": round(float(np.median(v)), 2), "win": round(float((v > 0).mean()), 3), "ci": q(boot(agg(sel, h)))}
        out["groups"][f"{k}|20|years"] = {int(y): round(float(np.nanmean([f[20][t, j] for t, j in items if px.index[t].year == y])), 2) for y in sorted({px.index[t].year for t, _ in items}) if any(np.isfinite(f[20][t, j]) for t, j in items if px.index[t].year == y)}
    U = lambda k, u: [e for e in ev[k] if bool(up[e[0]]) == u]
    for h in HS:
        for nm, a, b in (("H1 W3-NOW", ev["W3"], ev["NOW"]), ("W5-NOW", ev["W5"], ev["NOW"]), ("W3-LATE3", ev["W3"], ev["LATE3"]), ("H2 NOW up-down", U("NOW", True), U("NOW", False)), ("H3 STRONG-NOW", ev["STRONG"], ev["NOW"]), ("STRONG up-down", U("STRONG", True), U("STRONG", False))):
            A, B = agg(a, h), agg(b, h)
            with np.errstate(all="ignore"):
                out["tests"][f"{nm}|{h}"] = {"diff": round(float(A[0].sum() / A[1].sum() - B[0].sum() / B[1].sum()), 2), "ci": q(boot(A) - boot(B))}
    m = idx.rolling(200).mean()
    out["index"] = {"date": str(idx.index[-1].date()), "close": round(float(idx.iloc[-1]), 1), "sma200": round(float(m.iloc[-1]), 1), "sma200_20ago": round(float(m.iloc[-21]), 1)}
    return out


if __name__ == "__main__":
    tm = load_map(); tm = tm[tm["market"] == "kr"]
    c, v, i = load_prices("kr", tm)
    print("RESULT_JSON " + json.dumps(run(c, v, i, tm.set_index("code")["theme"]), ensure_ascii=False))
