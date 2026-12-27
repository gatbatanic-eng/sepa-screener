"""3~5단계 실행(개발 구간)과 7단계 공용 엔진.  실행: python -m index_compass.backtest"""
from __future__ import annotations

import json
import os
import shutil
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from . import cash as cashmod, model as M, policy as P
from .audit import git_info, md_table, table_hash
from .calendars import get_cal, sessions
from .features import asset_price, build_features
from .guard import data_end, read_dev_csv
from .labels import build_labels
from .settings import CONFIG_PATH, ROOT, dev_start, load_config
from .stage2 import cash_returns

LAB = ["C", "A", "B"]


def account_cash(sid, cfg):
    """공식 현금 금리. 한국은 CD91이 없으면 월간 대체 금리(탐색용)."""
    cal, cid = cfg["assets"][sid]["calendar"], cfg["stage2"]["cash_for"][sid]
    cr = cash_returns(cid, cal, cfg)
    if cr is not None:
        return cr, False
    r = read_dev_csv(f"{cid}_SUB")["Close"].dropna()
    return cashmod.daily_growth(r, sessions(cal, "1990-01-01", data_end()), 365, 75), True


def load_panel(sid, cfg):
    s2, cal = cfg["stage2"], cfg["assets"][sid]["calendar"]
    price = asset_price(sid, cfg)
    cash, sub = account_cash(sid, cfg)
    lab = build_labels(price, cal, s2["horizons"], s2["c_window"], s2["c_drawdown"], cash, last_data_date=data_end())
    feat = build_features(sid, cfg)
    x = M.panel_features(feat, sid, cfg)
    return dict(sid=sid, price=price, cash=cash, sub=sub, lab=lab, dec=feat["decision_utc"], x=x,
                score=M.rule_score(x, cfg), sess=get_cal(cal).sessions)


def predict_all(d, years, cfg):
    return {L: M.walk_forward(d["x"], d["score"], d["lab"], d["dec"], L, years, dev_start(cfg), cfg) for L in LAB}


def regime_policy(d, years, cfg):
    """연도별로 학습 구간에서 정한 국면 비중. 반환: 목표 원값, 학습 구간 평균 비중, 비중표."""
    raw, avg, tab = [], {}, []
    for y in years:
        tr = M.train_mask(d["lab"], "A", d["dec"], y, dev_start(cfg))
        w = M.regime_weights(d["score"]["regime"], d["lab"], tr, cfg)
        m = d["score"]["regime"].map(w).astype(float)
        raw.append(m[m.index.year == y])
        ins = m[(m.index >= dev_start(cfg)) & (m.index.year < y)]
        avg[y] = float(P.discretize(ins, cfg).mean())
        tab.append({"연도": y, **{k: round(v, 3) for k, v in w.items()}})
    return pd.concat(raw), avg, pd.DataFrame(tab)


def prob_policy(pred, model, cfg, with_ab):
    ab = lambda i, y=None: [pred[L][i] if y is None else pred[L][i][y] for L in ("A", "B")]  # noqa: E731
    raw = P.raw_weight(pred["C"][0], model, cfg, *(ab(0) if with_ab else ()))
    avg = {y: float(P.discretize(P.raw_weight(pred["C"][1][y], model, cfg, *(ab(1, y) if with_ab else ())), cfg).mean())
           for y in pred["C"][1]}
    return raw, avg


def compare(d, raw, avg, years, cfg, cost, full=False):
    """전략과 네 기준선(+사후 진단)을 같은 비용으로 계산."""
    price, cash = d["price"], d["cash"]
    days = price.index[(price.index.year >= years[0]) & (price.index.year <= years[-1])]
    w = P.discretize(raw.reindex(days), cfg)
    const = lambda v: {y: v for y in years}  # noqa: E731
    T = {"전략": P.changes_only(w), "단순보유": pd.Series([1.0], index=days[:1]),
         "60/40": P.fixed_targets(const(cfg["model"]["fixed_baseline"]), days, d["sess"]),
         "같은비중 고정": P.fixed_targets(avg, days, d["sess"]),
         "10개월 추세": P.trend_targets(price, days, d["sess"], cfg)}
    sims = {k: P.run_account(price, cash, t, days, cost) for k, t in T.items()}
    real = float(sims["전략"]["weight_after_close"].mean())
    sims["실현비중 고정(진단)"] = P.run_account(price, cash, P.fixed_targets(const(real), days, d["sess"]), days, cost)
    met = {k: P.metrics(s, price, cash) for k, s in sims.items()}
    return met, sims


def verdict(m):
    s, b, f, t = (m[k] for k in ("전략", "단순보유", "같은비중 고정", "10개월 추세"))
    first = s["샤프"] > b["샤프"] and s["최대낙폭"] > b["최대낙폭"]
    timing = first and s["샤프"] > f["샤프"] and s["샤프"] > t["샤프"] and s["최대낙폭"] > f["최대낙폭"]
    return first, timing


def run_asset(sid, cfg, years):
    d = load_panel(sid, cfg)
    pred = predict_all(d, years, cfg)
    ev = []
    for L in LAB:
        for r in M.evaluate(pred[L][0], d["lab"][L], cfg["model"]["alert_logit_gap"]):
            ev.append({"자산": sid, "라벨": L, **r})
    ce = [r for r in ev if r["라벨"] == "C" and r.get("합격")]
    main = max(ce, key=lambda r: r["개선도"])["모델"] if ce else None
    pols = {}
    rraw, ravg, rtab = regime_policy(d, years, cfg)
    pols["규칙국면"] = (rraw, ravg)
    for m in ("simple", "rule", "logit"):
        pols[f"{m}|C"] = prob_policy(pred, m, cfg, False)
        pols[f"{m}|C+AB"] = prob_policy(pred, m, cfg, True)
    return d, pred, ev, main, pols, rtab


def asset_tables(sid):
    """한 자산의 모든 표. 자산끼리 독립이라 병렬로 돌린다."""
    cfg = load_config()
    c = cfg["model"]
    years = list(range(c["first_test_year"], c["last_dev_test_year"] + 1))
    E, S, V, X, R, W, K = [], [], [], [], [], [], []
    d, pred, ev, main, pols, rtab = run_asset(sid, cfg, years)
    E += ev
    K.append(pred["C"][2].assign(자산=sid)); W.append(rtab.assign(자산=sid))
    for m in M.MODELS[1:]:
        R.append(M.reliability(pred["C"][0], d["lab"]["C"], m).assign(자산=sid))
    reg = d["score"]["regime"][lambda s: s.index.year >= years[0]]
    for name, (raw, avg) in pols.items():
        for cost in cfg["costs"]["sensitivity"]:
            met, sims = compare(d, raw, avg, years, cfg, cost)
            first, timing = verdict(met)
            is_main = main is not None and name == f"{main}|C"
            V.append({"자산": sid, "정책": name, "편도비용": cost, "주 정책": is_main, "1차 판정": first, "타이밍 인정": timing,
                      "샤프차(보유)": met["전략"]["샤프"] - met["단순보유"]["샤프"],
                      "샤프차(같은비중)": met["전략"]["샤프"] - met["같은비중 고정"]["샤프"],
                      "샤프차(실현비중)": met["전략"]["샤프"] - met["실현비중 고정(진단)"]["샤프"],
                      "샤프차(추세)": met["전략"]["샤프"] - met["10개월 추세"]["샤프"],
                      "낙폭차(보유)": met["전략"]["최대낙폭"] - met["단순보유"]["최대낙폭"],
                      "낙폭차(같은비중)": met["전략"]["최대낙폭"] - met["같은비중 고정"]["최대낙폭"]})
            for k, v in met.items():
                S.append({"자산": sid, "정책": name, "편도비용": cost, "계좌": k, **v})
            if cost == cfg["costs"]["base_one_way"]:
                for cn, (a, b) in c["crises"].items():
                    sh = {k: P.ex_period_sharpe(s, d["cash"], a, b) for k, s in sims.items()}
                    X.append({"자산": sid, "정책": name, "제외한 위기": cn, **{f"샤프차({k})": sh["전략"] - sh[k]
                              for k in ("단순보유", "같은비중 고정", "10개월 추세")}})
    cand = main is not None and not d["sub"] and any(
        v["자산"] == sid and v["주 정책"] and v["편도비용"] == cfg["costs"]["base_one_way"] and v["타이밍 인정"] for v in V)
    S_reg = reg.value_counts(normalize=True).round(3).to_dict()
    print(f"{sid:7s} 주모델={main} 탐색용={d['sub']} 봉인후보={cand} 국면={S_reg}", flush=True)
    V.append({"자산": sid, "정책": "== 결론", "주 정책": main, "1차 판정": cand})
    return E, S, V, X, R, W, K


def run(write=True):
    cfg = load_config()
    with ProcessPoolExecutor(min(3, os.cpu_count() or 1)) as ex:
        parts = list(ex.map(asset_tables, cfg["assets"]))
    E, S, V, X, R, W, K = ([r for part in parts for r in part[i]] for i in range(7))
    vf = pd.DataFrame(V)
    concl = vf[vf["정책"] == "== 결론"][["자산", "주 정책", "1차 판정"]].rename(columns={"주 정책": "주 모델(C 합격)", "1차 판정": "봉인 검증 후보"})
    res = {"probability": pd.DataFrame(E), "accounts": pd.DataFrame(S), "verdict": vf[vf["정책"] != "== 결론"],
           "ex_crisis": pd.DataFrame(X), "reliability_C": pd.concat(R), "regime_weights": pd.concat(W),
           "logit_choices_C": pd.concat(K), "conclusion": concl}
    if write:
        out = ROOT / "reports" / "stage3_5"
        out.mkdir(parents=True, exist_ok=True)
        for k, v in res.items():
            v.to_csv(out / f"{k}.csv", index=False, encoding="utf-8-sig", float_format="%.6g")
        shutil.copy(CONFIG_PATH, out / "config_snapshot.yaml")
        info = {"git": git_info(), "해시": {k: table_hash(v.round(8)) for k, v in res.items()}}
        (out / "run_info.txt").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


if __name__ == "__main__":
    print(run()["conclusion"].to_string(index=False))
