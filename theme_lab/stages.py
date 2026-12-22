"""테마 단계(싹·확산·주도·식음) 규칙의 과거 검증. (python -m theme_lab.stages)
규칙과 합격 기준은 2026-12-22, 이 백테스트 결과를 보기 전에 고정했다. 결과를 보고 바꾸지 않는다(바꾸면 새 계열).

자료: 현재 세파 유니버스(한국 유동성 상위 약 700, 미국 S&P500 등 511)의 Yahoo 수정주가. 평가 2022-01-03부터. 매 거래일 t의 종가까지만 쓴다.
보완(2026-12-22, 결과를 보기 전): 분류표에서 테마로 묶이지 않는 '개별 재료' 종목은 단계 판정에서 뺀다(ALL 평균에는 남는다).
대상 종목: 과거 252거래일 이상, 20일 평균 거래대금 한국 5억원·미국 2천만달러 이상. 테마는 대상 종목이 5개 이상인 날만 판정한다.
RS: 지수 대비 초과수익(21·63·126·252일)의 그날 백분위를 0.10·0.40·0.30·0.20으로 가중(세파 RS v2와 같은 식). 변화 = RS - 20거래일 전 RS.
테마 지표: 강도 = RS 중앙값, 변화 = 강도 - 같은 종목들의 20일 전 RS 중앙값, 급가속 비율 = RS 변화 +15 이상 종목 비율, 거래 증가 = 5일/60일 거래대금 비율이 그날 테마들의 중앙값보다 큼.
단계
  SPROUT 싹    변화 순위 3위 이내가 3거래일 연속
  SPREAD 확산  SPROUT & 급가속 비율 30% 이상 & 거래 증가
  LEAD   주도  강도 순위 3위 이내가 3거래일 연속
  FADE   식음  LEAD & 변화 < 0
종목(단계 테마마다 3개): RS3 = RS 높은 순, ACC3 = RS 변화 큰 순(5일/60일 거래대금 비율 1 초과만). 참고 TREND = 세파 8/8(조건 1~7 + RS 80 이상).
비교 신호: RET20 = 20일 수익률 상위 3개 테마(3일 연속).
성과: 다음 거래일 종가 진입, 5·10·20·40·60거래일 뒤 종가. 같은 날 대상 종목 전체 평균(ALL) 대비 차이. 날짜별 평균을 한 관측치로 보고 이동 블록 부트스트랩(블록=보유일) 95% 구간.
운용형: 매일 자본의 1/20을 그날 신호에 넣고 20일 보유(신호가 없으면 현금, 이자 0). 왕복 비용 한국 0.5%·미국 0.2%.
대조군: 종목의 테마 이름표를 무작위로 섞은 40회, 그리고 기존 업종 분류.
사전 판정(20거래일 기준, 시장별)
  A 변화 > 순위   : (SPROUT의 ACC3 - LEAD의 RS3) 차이의 95% 하한 > 0
  B 확산의 우위   : SPREAD 테마의 ALL 대비 95% 하한 > 0, 연도 5개 중 3개 이상 양수, 지수 200일선 위·아래 모두 양수, 섞은 이름표 40회 중 95% 이상보다 높음
  C 운용 가능성   : SPREAD의 ACC3 운용형(비용 후)이 2022~2024와 2025~ 두 구간 모두에서 지수와 ALL보다 높음
  B와 C 모두 → 매매 후보 / A만 → 관찰 화면 / 그 밖 → 시황 정리용
한계: 현재 상장·구성 종목만 써서 생존편향이 있고, 테마 분류도 2026년 현재 시점의 것이라 과거에 소급하면 유리하게 보일 수 있다. 참고용이며 매수 신호가 아니다."""
from __future__ import annotations

import json
import logging
import os

import numpy as np
import pandas as pd

from .data import OUT, daily_returns, load_map, load_prices
from .review import sectors

log = logging.getLogger("theme_lab.stages")
EVAL_START = os.environ.get("TL_EVAL_START") or "2022-01-03"
HORIZONS = (5, 10, 20, 40, 60)
WEIGHTS = {21: 0.10, 63: 0.40, 126: 0.30, 252: 0.20}
TOP, HOLD_DAYS, MIN_MEMBERS, ACCEL, ACCEL_SHARE, PICKS = 3, 3, 5, 15.0, 0.30, 3
MIN_TV = {"kr": 5e8, "us": 2e7}
COST = {"kr": 0.005, "us": 0.002}
TRANCHE = 20
N_BOOT, SEED, N_SHUFFLE = 2000, 20261222, int(os.environ.get("TL_SHUFFLE") or 40)
NO_THEME = "개별 재료"
STAGES = ("SPROUT", "SPREAD", "LEAD", "FADE", "RET20")


def prepare(close: pd.DataFrame, tv: pd.DataFrame, idx: pd.Series, market: str) -> dict:
    ret = daily_returns(close, market)
    px = (1 + ret.fillna(0)).cumprod().where(close.ffill(limit=5).notna())      # 자료 오류(제한폭 초과)를 뺀 누적 가격
    valid = (close.notna().rolling(252, min_periods=1).sum() >= 240) & close.notna() & (tv.rolling(20, min_periods=10).mean() >= MIN_TV[market])
    rs = 0
    for p, w in WEIGHTS.items():
        ex = (px / px.shift(p) - 1).where(valid).sub(idx / idx.shift(p) - 1, axis=0)
        rs = rs + w * ex.rank(axis=1, pct=True) * 100
    rs = rs.where(valid)
    chg = rs - rs.shift(20)
    sma = {n: px.rolling(n).mean() for n in (50, 150, 200)}
    hi, lo = px.rolling(252, min_periods=240).max(), px.rolling(252, min_periods=240).min()
    trend = (px > sma[150]) & (px > sma[200]) & (sma[150] > sma[200]) & (sma[200] > sma[200].shift(20)) & (sma[50] > sma[150]) & (px > sma[50]) \
        & (px >= lo * 1.30) & (px >= hi * 0.75) & (rs >= 80) & valid
    held = px.ffill()
    fwd = {h: (held.shift(-1 - h) / held.shift(-1) - 1).where(valid) for h in HORIZONS}
    for h in HORIZONS:
        fwd[h].iloc[len(px) - 1 - h:] = np.nan
    return {"ret": ret, "px": px, "valid": valid, "rs": rs, "chg": chg, "trend": trend, "fwd": fwd, "idx": idx,
            "tv5": tv.rolling(5, min_periods=3).mean(), "tv60": tv.rolling(60, min_periods=30).mean(), "ret20": px / px.shift(20) - 1}


def _by(df: pd.DataFrame, lab: np.ndarray, names: list[str], fn: str) -> pd.DataFrame:
    a = df.to_numpy(float)
    out = {}
    with np.errstate(all="ignore"):
        for n in names:
            m = a[:, lab == n]
            out[n] = getattr(np, fn)(m, axis=1) if m.shape[1] else np.full(len(a), np.nan)
    return pd.DataFrame(out, index=df.index)


def _streak(flag: pd.DataFrame) -> pd.DataFrame:
    return flag.astype(float).rolling(HOLD_DAYS, min_periods=HOLD_DAYS).sum() == HOLD_DAYS


def theme_stages(d: dict, label: pd.Series) -> dict[str, pd.DataFrame]:
    import warnings
    warnings.filterwarnings("ignore", message="(All-NaN|Mean of empty|Degrees)")
    cols = d["rs"].columns
    lab = label.reindex(cols).fillna("").to_numpy()
    names = sorted(x for x in set(lab) if x)
    ok_stock = d["rs"].notna() & d["chg"].notna()
    n = _by(ok_stock.astype(float), lab, names, "nansum")
    elig = n >= MIN_MEMBERS
    rs, past = d["rs"].where(ok_stock), (d["rs"] - d["chg"]).where(ok_stock)
    strength = _by(rs, lab, names, "nanmedian").where(elig)
    delta = (strength - _by(past, lab, names, "nanmedian")).where(elig)
    accel = _by((d["chg"] >= ACCEL).astype(float).where(ok_stock), lab, names, "nanmean")
    tvr = (_by(d["tv5"].where(d["valid"]), lab, names, "nansum") / _by(d["tv60"].where(d["valid"]), lab, names, "nansum")).where(elig)
    r20 = _by(d["ret20"].where(ok_stock), lab, names, "nanmean").where(elig)
    top = lambda x: _streak(x.rank(axis=1, ascending=False, method="first") <= TOP)
    sprout, lead = top(delta), top(strength)
    return {"SPROUT": sprout, "SPREAD": sprout & (accel >= ACCEL_SHARE) & tvr.gt(tvr.median(axis=1), axis=0),
            "LEAD": lead, "FADE": lead & (delta < 0), "RET20": top(r20)}


def pick_masks(d: dict, label: pd.Series, st: dict[str, pd.DataFrame]) -> dict[str, np.ndarray]:
    """단계별 종목 선택(행=날짜, 열=종목). ALL=단계 테마의 대상 종목 전체, RS3·ACC3=테마마다 3개."""
    cols = d["rs"].columns
    lab = label.reindex(cols).fillna("").to_numpy()
    rs, chg = d["rs"].to_numpy(float), d["chg"].to_numpy(float)
    ok = np.isfinite(rs) & np.isfinite(chg)
    tvup = (d["tv5"].to_numpy(float) > d["tv60"].to_numpy(float))
    rank = {k: np.zeros(ok.shape, bool) for k in ("RS3", "ACC3")}
    for n in set(lab) - {""}:
        j = np.flatnonzero(lab == n)
        for k, v, m in (("RS3", rs, ok), ("ACC3", chg, ok & tvup)):
            a = np.where(m[:, j], v[:, j], -np.inf)
            o = np.argsort(np.argsort(-a, axis=1, kind="stable"), axis=1, kind="stable")
            rank[k][:, j] = (o < PICKS) & np.isfinite(a)
    out = {}
    for s in STAGES:
        f = st[s]
        on = np.zeros(ok.shape, bool)
        for n in f.columns:
            j = np.flatnonzero(lab == n)
            on[:, j] = f[n].to_numpy(bool)[:, None]
        out[f"{s}/ALL"] = on & ok
        out[f"{s}/RS3"], out[f"{s}/ACC3"] = on & rank["RS3"], on & rank["ACC3"]
    return out


def daily_mean(fwd: np.ndarray, mask: np.ndarray, lab: np.ndarray | None) -> np.ndarray:
    """날짜별 평균. lab이 있으면 테마별 평균을 낸 뒤 테마끼리 평균한다(큰 테마가 좌우하지 않게)."""
    use = mask & np.isfinite(fwd)
    v = np.where(use, fwd, 0.0)
    if lab is None:
        c = use.sum(1)
        return np.where(c > 0, v.sum(1) / np.maximum(c, 1), np.nan)
    tot, k = np.zeros(len(v)), np.zeros(len(v))
    for n in set(lab) - {""}:
        j = lab == n
        c = use[:, j].sum(1)
        tot += np.where(c > 0, v[:, j].sum(1) / np.maximum(c, 1), 0.0)
        k += c > 0
    return np.where(k > 0, tot / np.maximum(k, 1), np.nan)


def boot_ci(x: np.ndarray, block: int) -> list[float] | None:
    """빈 날(신호 없음)은 NaN으로 두고 달력 순서를 유지한 이동 블록 부트스트랩."""
    if np.isfinite(x).sum() < 2 * block or len(x) < 4 * block:
        return None
    rng = np.random.default_rng(SEED)
    k = int(np.ceil(len(x) / block))
    s = rng.integers(0, len(x) - block + 1, (N_BOOT, k))
    b = x[(s[:, :, None] + np.arange(block)).reshape(N_BOOT, -1)]
    with np.errstate(all="ignore"):
        m = np.nanmean(b, axis=1)
    return [round(float(q) * 100, 2) for q in np.nanpercentile(m, [2.5, 97.5])]


def summarize(diff: np.ndarray, h: int, dates: pd.DatetimeIndex, up: np.ndarray) -> dict:
    fin = np.isfinite(diff)
    if not fin.any():
        return {"days": 0}
    m = lambda f: None if not (fin & f).any() else round(float(diff[fin & f].mean()) * 100, 2)
    return {"days": int(fin.sum()), "mean": m(fin), "ci": boot_ci(diff, h), "posDays": round(float((diff[fin] > 0).mean()), 3),
            "years": {int(y): m(np.asarray(dates.year == y)) for y in sorted(set(dates.year))}, "above200": m(up), "below200": m(~up),
            "firstHalf": m(np.asarray(dates.year <= 2024)), "secondHalf": m(np.asarray(dates.year >= 2025))}


def tranche_curve(ret: np.ndarray, mask: np.ndarray, cost: float) -> np.ndarray:
    """t일 신호 → t+1 종가 매수 → t+2..t+1+20 수익. 매일 1/20씩. 반환은 일간 수익률."""
    n, c = len(ret), mask.sum(1)
    r = np.where(np.isfinite(ret), ret, 0.0)
    out = np.zeros(n)
    for t in range(n):
        if c[t] == 0:
            continue
        a, b = t + 2, min(t + 2 + TRANCHE, n)
        if a < n:
            v = np.cumprod(1 + r[a:b][:, mask[t]], axis=0).mean(1)               # 보유 중 비중을 다시 맞추지 않는다
            out[a:b] += np.diff(np.r_[1.0, v]) / TRANCHE
            out[a] -= cost / TRANCHE
    return out


def curve_stats(r: np.ndarray, dates: pd.DatetimeIndex) -> dict:
    def one(x):
        eq = np.cumprod(1 + x)
        return {"totalPct": round(float(eq[-1] - 1) * 100, 1), "annPct": round(float(eq[-1] ** (252 / len(x)) - 1) * 100, 1),
                "mddPct": round(float((eq / np.maximum.accumulate(np.r_[1.0, eq])[1:] - 1).min()) * 100, 1)}
    y = np.asarray(dates.year)
    return {**one(r), "first": one(r[y <= 2024]), "second": one(r[y >= 2025]), "years": {int(k): one(r[y == k])["totalPct"] for k in sorted(set(y))}}


def evaluate(d: dict, label: pd.Series, market: str, full: bool = True) -> dict:
    st = theme_stages(d, label)
    masks = pick_masks(d, label, st)
    ev = np.asarray(d["rs"].index >= EVAL_START)
    dates = d["rs"].index[ev]
    lab = label.reindex(d["rs"].columns).fillna("").to_numpy()
    up = (d["idx"] > d["idx"].rolling(200).mean()).to_numpy()[ev]
    allm = (d["rs"].notna() & d["chg"].notna()).to_numpy()
    hs = HORIZONS if full else (20,)
    res: dict = {"signals": {}, "pairs": {}}
    series: dict = {}
    for h in hs:
        f = d["fwd"][h].to_numpy(float)[ev]
        base = daily_mean(f, allm[ev], None)
        for k, m in masks.items():
            if not full and k not in ("SPROUT/ALL", "SPREAD/ALL", "LEAD/ALL", "SPROUT/ACC3", "SPREAD/ACC3", "LEAD/RS3"):
                continue
            x = daily_mean(f, m[ev], lab) - base
            series[(k, h)] = x
            if full:
                res["signals"].setdefault(k, {})[h] = {**summarize(x, h, dates, up), "stockDays": int((m[ev] & np.isfinite(f)).sum())}
            else:
                res["signals"][k] = float(np.nanmean(x)) if np.isfinite(x).any() else np.nan
        if full:
            x = daily_mean(f, (d["trend"].to_numpy(bool) & allm)[ev], None) - base
            res["signals"].setdefault("TREND", {})[h] = summarize(x, h, dates, up)
            for a, b in (("SPROUT/ACC3", "LEAD/RS3"), ("SPROUT/ALL", "LEAD/ALL"), ("SPREAD/ALL", "LEAD/ALL"), ("SPREAD/ACC3", "LEAD/RS3"), ("SPROUT/ACC3", "SPROUT/RS3"), ("SPREAD/ALL", "RET20/ALL")):
                res["pairs"].setdefault(f"{a} - {b}", {})[h] = summarize(series[(a, h)] - series[(b, h)], h, dates, up)
    if not full:
        return res
    # 새로 단계에 들어온 사건만(같은 테마 직전 20거래일 안 재진입 제외)
    res["newEntries"] = {}
    f = d["fwd"][20].to_numpy(float)[ev]
    base = daily_mean(f, allm[ev], None)
    for s in STAGES:
        on = st[s].to_numpy(bool)
        prior = pd.DataFrame(on).shift(1).rolling(20, min_periods=1).max().fillna(0).to_numpy() > 0
        new = (on & ~prior)[ev]
        m = np.zeros(allm.shape, bool)[ev]
        for i, n in enumerate(st[s].columns):
            m[:, lab == n] = new[:, i][:, None]
        res["newEntries"][s] = {"events": int(new.sum()), **summarize(daily_mean(f, m & allm[ev], lab) - base, 20, dates, up)}
    r = d["ret"].to_numpy(float)
    cv = {k: curve_stats(tranche_curve(r[ev], masks[k][ev], COST[market]), dates) for k in ("SPROUT/ALL", "SPREAD/ALL", "LEAD/ALL", "SPROUT/ACC3", "SPREAD/ACC3", "LEAD/RS3")}
    cv["TREND"] = curve_stats(tranche_curve(r[ev], (d["trend"].to_numpy(bool) & allm)[ev], COST[market]), dates)
    cv["ALL"] = curve_stats(tranche_curve(r[ev], allm[ev], COST[market]), dates)
    cv["INDEX"] = curve_stats(d["idx"].pct_change().fillna(0).to_numpy()[ev], dates)
    res["portfolio"] = cv
    res["daysWithSignal"] = {s: round(float(st[s].to_numpy(bool)[ev].any(1).mean()), 3) for s in STAGES}
    last = {s: [n for n in st[s].columns if bool(st[s][n].iloc[-1])] for s in STAGES}
    res["latest"] = {"date": str(d["rs"].index[-1].date()), **last}
    return res


def verdict(m: dict) -> dict:
    a = m["pairs"]["SPROUT/ACC3 - LEAD/RS3"][20]
    b = m["signals"]["SPREAD/ALL"][20]
    p = m["portfolio"]
    A = bool(a.get("ci") and a["ci"][0] > 0)
    yrs = [v for v in (b.get("years") or {}).values() if v is not None]
    parts = {"ci": bool(b.get("ci") and b["ci"][0] > 0), "years": sum(v > 0 for v in yrs) >= 3, "regimes": all((b.get(k) or -1) > 0 for k in ("above200", "below200")),
             "shuffle": m["shuffle"]["SPREAD/ALL"]["pctBelow"] >= 95}
    C = all(p["SPREAD/ACC3"][k]["totalPct"] > max(p["INDEX"][k]["totalPct"], p["ALL"][k]["totalPct"]) for k in ("first", "second"))
    B = all(parts.values())
    return {"A": A, "B": B, "Bparts": parts, "C": C, "result": "매매 후보" if B and C else "관찰 화면" if A else "시황 정리용"}


def run(market: str, tm: pd.DataFrame) -> dict:
    close, tv, idx = load_prices(market, tm)
    d = prepare(close, tv, idx, market)
    sub = tm[tm["market"] == market].set_index("code")
    sub["theme"] = sub["theme"].where(sub["theme"] != NO_THEME, "")
    out = evaluate(d, sub["theme"], market)
    out["universe"] = {"stocks": int(close.shape[1]), "from": str(close.index[0].date()), "to": str(close.index[-1].date()),
                       "validPerYear": {int(y): int(g.sum(axis=1).mean()) for y, g in d["valid"].groupby(d["valid"].index.year)}}
    rng = np.random.default_rng(SEED)
    codes, null = list(close.columns), []
    lab = sub["theme"].reindex(codes)
    for i in range(N_SHUFFLE):
        null.append(evaluate(d, pd.Series(rng.permutation(lab.to_numpy()), index=codes), market, full=False)["signals"])
        log.info("%s 섞기 %d/%d", market, i + 1, N_SHUFFLE)
    out["shuffle"] = {}
    for k in null[0]:
        v, act = np.array([n[k] for n in null], float), out["signals"][k][20].get("mean")
        out["shuffle"][k] = {"actual": act, "nullMean": round(float(np.nanmean(v)) * 100, 2), "nullP5": round(float(np.nanpercentile(v, 5)) * 100, 2), "nullP95": round(float(np.nanpercentile(v, 95)) * 100, 2),
                             "pctBelow": round(float(np.mean(v * 100 < act)) * 100, 1) if act is not None else 0.0}
    s = evaluate(d, sub["sector"], market)
    out["oldSector"] = {k: s["signals"][k][20] for k in ("SPROUT/ALL", "SPREAD/ALL", "LEAD/ALL", "SPROUT/ACC3", "LEAD/RS3")}
    out["verdict"] = verdict(out)
    return out


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    tm = sectors(load_map())
    OUT.mkdir(parents=True, exist_ok=True)
    res = {"rulesFrozen": "2026-12-22", "evalStart": EVAL_START, "markets": {m: run(m, tm) for m in ("kr", "us")}}
    (OUT / "stages.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    from .supplement import run_all
    run_all(tm)


if __name__ == "__main__":
    main()
