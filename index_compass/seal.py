"""7단계 봉인 검증(단 한 번).

예행연습(개발 자료 2019~2022, 봉인을 열지 않음):  python -m index_compass.seal
실제 개봉(되돌릴 수 없음):                         python -m index_compass.seal --open
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone

import pandas as pd

from . import backtest as B, model as M
from .audit import git_info, md_table
from .guard import unseal
from .settings import ROOT, dev_start, load_config

OUT = ROOT / "reports" / "stage7"


def judge(met, c):
    if met["단순보유"]["최대낙폭"] > c["undecided_if_bh_mdd_above"] or met["전략"]["매매 횟수"] < c["undecided_if_trades_below"]:
        return "미판정"
    return "통과" if B.verdict(met)[1] else "제외"


def evaluate(years, cfg):
    c = cfg["sealed_eval"]
    d = B.load_panel(c["asset"], cfg)
    pred = {"C": M.walk_forward(d["x"], d["score"], d["lab"], d["dec"], "C", years, dev_start(cfg), cfg)}
    prob = pd.DataFrame([r for r in M.evaluate(pred["C"][0], d["lab"]["C"], cfg["model"]["alert_logit_gap"])
                         if r["모델"] in ("base", c["model"])])
    raw, avg = B.prob_policy(pred, c["model"], cfg, False)
    rows, res = [], {}
    for cost in cfg["costs"]["sensitivity"]:
        met, sims = B.compare(d, raw, avg, years, cfg, cost)
        res[cost] = judge(met, c)
        rows += [{"편도비용": cost, "계좌": k, **v} for k, v in met.items()]
    span = f"{sims['전략'].index[0].date()}~{sims['전략'].index[-1].date()}"
    return prob, pd.DataFrame(rows), res[cfg["costs"]["base_one_way"]], res, span


def main(argv):
    cfg = load_config(); c = cfg["sealed_eval"]
    if "--open" not in argv:
        prob, acc, v, res, span = evaluate([2019, 2020, 2021, 2022], cfg)
        print(f"[예행연습, 개발 자료 {span}] 비용별 {res}\n", prob.round(3).to_string(index=False), "\n", acc.round(3).to_string(index=False))
        return 0
    marker = OUT / "OPENED.txt"
    if marker.exists():
        print("이미 봉인을 열었다. 같은 구간을 다시 채점하지 않는다."); return 1
    g = git_info()
    if g["dirty_files"]:
        print("커밋되지 않은 변경이 있어 중단. 동결된 커밋에서만 실행한다."); return 1
    OUT.mkdir(parents=True, exist_ok=True)
    marker.write_text(f"{datetime.now(timezone.utc).isoformat()} commit {g['commit']}\n", encoding="utf-8")
    end = pd.Timestamp(c["end_date"])
    with unseal("7단계 봉인 검증(1회)", end=end):
        prob, acc, v, res, span = evaluate(list(range(c["start_year"], end.year + 1)), cfg)
    prob.to_csv(OUT / "probability.csv", index=False, encoding="utf-8-sig")
    acc.to_csv(OUT / "accounts.csv", index=False, encoding="utf-8-sig")
    (OUT / "stage7_report.md").write_text(
        f"# 7단계 봉인 검증: {c['asset']} / {c['model']}\n\n- 구간 {span}, 커밋 {g['commit']}\n- **판정(비용 0.10%): {v}**, 비용별 {res}\n\n"
        + md_table(prob.round(4)) + "\n" + md_table(acc.round(4)), encoding="utf-8")
    print(f"판정: {v} {res}\n", prob.round(3).to_string(index=False), "\n", acc.round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
