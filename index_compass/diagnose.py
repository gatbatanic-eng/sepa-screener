"""판정에 쓰지 않는 사후 진단: 확률 개선의 출처와 샤프 차이의 대략적 오차."""
import numpy as np
import pandas as pd

from . import backtest as B, model as M
from .settings import ROOT, load_config


def main():
    cfg = load_config(); c = cfg["model"]; years = list(range(c["first_test_year"], c["last_dev_test_year"] + 1))
    rows = []
    for sid, m in (("SP500", "rule"), ("NASDAQ", "simple"), ("SOX", "simple")):
        d = B.load_panel(sid, cfg)
        pred = {"C": M.walk_forward(d["x"], d["score"], d["lab"], d["dec"], "C", years, B.dev_start(cfg), cfg)}
        P = pred["C"][0]; y = d["lab"]["C"].reindex(P.index).dropna(); P = P.loc[y.index]
        raw, avg = B.prob_policy(pred, m, cfg, False)
        met, sims = B.compare(d, raw, avg, years, cfg, cfg["costs"]["base_one_way"])
        r = pd.DataFrame({k: s["nav"].pct_change() for k, s in sims.items()}).dropna()
        T = len(r) / 252
        row = {"자산": sid, "모델": m, "실제 빈도": y.mean(), "평균 기준확률": P["base"].mean(), "평균 예측": P[m].mean(),
               "개선도(학습 기준확률 대비)": M.bss(y, P[m], P["base"]), "개선도(사후 실제빈도 상수 대비)": M.bss(y, P[m], y.mean())}
        for k in ("단순보유", "같은비중 고정", "10개월 추세"):
            rho = r["전략"].corr(r[k]); se = np.sqrt(2 * (1 - rho) / T); df = met["전략"]["샤프"] - met[k]["샤프"]
            row[f"샤프차/오차({k})"] = f"{df:+.3f}/{se:.3f}"
        ann = (1 + r).groupby(r.index.year).prod() - 1
        row["보유보다 나은 해"] = f"{int((ann['전략'] > ann['단순보유']).sum())}/{len(ann)}"
        row["추세보다 나은 해"] = f"{int((ann['전략'] > ann['10개월 추세']).sum())}/{len(ann)}"
        rows.append(row)
    t = pd.DataFrame(rows).round(4)
    t.to_csv(ROOT / "reports" / "stage3_5" / "diagnostics.csv", index=False, encoding="utf-8-sig")
    print(t.T.to_string())


if __name__ == "__main__":
    main()
