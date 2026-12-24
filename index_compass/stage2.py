"""2단계 실행: 라벨·신호 패널을 만들고(data/derived, 커밋 안 함) 요약 보고서를 쓴다.

실행:  python -m index_compass.stage2
보고서: index_compass/reports/stage2/
"""
from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import cash as cashmod
from .audit import git_info, md_table, table_hash
from .calendars import sessions
from .features import asset_price, build_features, feature_columns
from .guard import data_end, read_dev_csv
from .labels import build_labels
from .settings import CONFIG_PATH, ROOT, dev_end, dev_start, load_config, path_of

OUT_DIR = ROOT / "reports" / "stage2"
LABELS = ["A", "B", "A0_20", "A0_60", "C", "C2"]
H_OF = {"A": 20, "A0_20": 20, "B": 60, "A0_60": 60, "C": 60, "C2": 60}


def cash_returns(cid: str, calendar: str, cfg: dict) -> pd.Series | None:
    meta_p = path_of("meta") / f"{cid}.json"
    if not meta_p.exists() or json.load(open(meta_p, encoding="utf-8")).get("status") != "ok":
        return None
    spec = cfg["cash"][cid]
    r = read_dev_csv(cid)["Close"].dropna()
    if spec.get("quote") == "discount":
        r = cashmod.discount_to_bey(r, spec.get("maturity_days", 91))
    sess = sessions(calendar, "1990-01-01", data_end())
    return cashmod.daily_growth(r, sess, spec.get("daycount", 365), cfg["stage2"]["cash_max_stale_days"])


def build_asset(sid: str, cfg: dict) -> tuple[pd.DataFrame, pd.DataFrame, str]:
    s2 = cfg["stage2"]
    cal = cfg["assets"][sid]["calendar"]
    p = asset_price(sid, cfg)
    cid = s2["cash_for"][sid]
    cr = cash_returns(cid, cal, cfg)
    note = "-" if cr is not None else f"현금 계열 {cid} 보류 → A·B(현금 초과) 미산출, A0·B0·C 만 산출"
    lab = build_labels(p, cal, s2["horizons"], s2["c_window"], s2["c_drawdown"], cr, last_data_date=data_end())
    feat = build_features(sid, cfg)
    return lab, feat, note


def label_summary(sid: str, lab: pd.DataFrame, note: str) -> list[dict]:
    rows = []
    in_dev = lab[(lab.index >= dev_start()) & (lab.index <= dev_end())]
    for L in LABELS:
        v = in_dev[L]
        conf = v.dropna()
        h = H_OF[L]
        rows.append({
            "자산": sid, "라벨": L, "기간(거래일)": h, "판단일 수": len(v), "확정": len(conf),
            "미확정(끝부분)": int(v.isna().sum()),
            "마지막 확정 판단일": conf.index.max().date().isoformat() if len(conf) else None,
            "사건 비율": round(float(conf.mean()), 4) if len(conf) else None,
            "겹치지 않는 표본(≈확정/기간)": int(len(conf) / h) if len(conf) else 0,
            "비고": note if L in ("A", "B") else "-",
        })
    return rows


def feature_summary(sid: str, feat: pd.DataFrame) -> list[dict]:
    rows = []
    f = feat[(feat.index >= dev_start()) & (feat.index <= dev_end())]
    ages = {c[4:]: f[c] for c in f.columns if c.startswith("age_")}
    for c in feature_columns(f):
        src = next((k for k in ages if c.startswith(k) or k == "own"), None)
        first = f[c].first_valid_index()
        rows.append({"자산": sid, "신호": c, "첫 사용 가능 판단일": first.date().isoformat() if first is not None else None,
                     "결측률(2000~2022)": round(float(f[c].isna().mean()), 4)})
    for k, a in ages.items():
        rows.append({"자산": sid, "신호": f"[관측 나이] {k}", "첫 사용 가능 판단일": None,
                     "결측률(2000~2022)": None, "나이 중앙값(일)": float(a.median()), "나이 최대(일)": float(a.max())})
    return rows


TIMING_DATES = {
    "미국 금요일(겨울)": "2022-03-04", "미국 금요일(여름)": "2022-07-15", "한국 월요일": "2022-03-07",
    "미국 독립기념일 다음날": "2022-07-05", "추석 직전 한국 거래일": "2022-09-08",
    "추석 다음 한국 거래일": "2022-09-13", "추수감사절 다음날(조기폐장)": "2022-11-25",
}


def timing_check(all_feat: dict) -> list[dict]:
    rows = []
    for label, d in TIMING_DATES.items():
        d = pd.Timestamp(d)
        for sid, f in all_feat.items():
            if d not in f.index:
                continue
            r = f.loc[d]
            rows.append({"사례": label, "자산": sid, "판단일 t": d.date().isoformat(),
                         "판단 시각(KST)": r["decision_utc"].tz_convert("Asia/Seoul").strftime("%Y-%m-%d %H:%M"),
                         "자기 종가 관측일": _d(r.get("obs_own")),
                         "S&P/코스피 상대(RS_KQ_KS) 관측일": _d(r.get("obs_RS_KQ_KS")),
                         "SOX/S&P(RS_SOX_SPX) 관측일": _d(r.get("obs_RS_SOX_SPX")),
                         "미10년 관측일": _d(r.get("obs_US10Y")), "VIX 관측일": _d(r.get("obs_VIX")),
                         "원달러 관측일": _d(r.get("obs_USDKRW"))})
    return rows


def _d(x):
    return None if x is None or pd.isna(x) else pd.Timestamp(x).date().isoformat()


def run(write: bool = True) -> dict:
    cfg = load_config()
    out_dir = path_of("data_dir") / "derived"
    out_dir.mkdir(parents=True, exist_ok=True)
    lab_rows, feat_rows, all_feat, notes = [], [], {}, {}
    for sid in cfg["assets"]:
        lab, feat, note = build_asset(sid, cfg)
        lab.to_csv(out_dir / f"{sid}_labels.csv")
        feat.to_csv(out_dir / f"{sid}_features.csv")
        lab_rows += label_summary(sid, lab, note)
        feat_rows += feature_summary(sid, feat)
        all_feat[sid] = feat
        notes[sid] = note
        print(f"  {sid:7s} 판단일 {len(lab):5d}  신호 {len(feature_columns(feat))}개  {note}")
    res = {"labels": pd.DataFrame(lab_rows), "features": pd.DataFrame(feat_rows),
           "timing": pd.DataFrame(timing_check(all_feat))}
    res["hashes"] = {k: table_hash(v) for k, v in res.items() if isinstance(v, pd.DataFrame)}
    if write:
        write_report(res, cfg)
    return res


def write_report(res: dict, cfg: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    res["labels"].to_csv(OUT_DIR / "label_summary.csv", index=False, encoding="utf-8-sig")
    res["features"].to_csv(OUT_DIR / "feature_summary.csv", index=False, encoding="utf-8-sig")
    res["timing"].to_csv(OUT_DIR / "timing_check.csv", index=False, encoding="utf-8-sig")
    shutil.copy(CONFIG_PATH, OUT_DIR / "config_snapshot.yaml")
    g = git_info()
    fs = res["features"]
    wide = fs[fs["신호"].str.startswith("[") == False].pivot(index="신호", columns="자산", values="첫 사용 가능 판단일")  # noqa: E712
    md = ["# Index Compass 2단계: 목표변수와 시간 정렬\n",
          f"- 실행(UTC): {datetime.now(timezone.utc).isoformat(timespec='seconds')} / git {g['commit']} ({g['branch']})",
          f"- 개발 구간 {cfg['dev_start_date']}~{cfg['dev_end_date']} (봉인 자료 미사용). 표 해시: {res['hashes']}",
          "- 체결: t 종가 신호 → 다음 현지 거래일 e 종가 체결. R(h)=P(e+h)/P(e)−1. 정답 확정 = 종료일 실제 마감 시각",
          "- 이 단계는 예측·비중을 만들지 않는다. 사건 비율은 4단계 '기준 확률'의 참고값일 뿐이다.\n",
          "## 1. 라벨 요약 (판단일 2000-01-01~2022-12-31)\n", md_table(res["labels"]),
          "\n겹치지 않는 표본: 60일 라벨은 이웃 행끼리 59일이 겹치므로 독립 표본 수는 대략 확정 수/60이다.\n",
          "\n## 2. 신호별 첫 사용 가능 판단일\n", md_table(wide.reset_index()),
          "\n## 3. 관측 나이(판단일 − 사용한 관측일, 달력일)\n",
          md_table(fs[fs["신호"].str.startswith("[")][["자산", "신호", "나이 중앙값(일)", "나이 최대(일)"]]),
          "\n## 4. 시차 정렬 확인 사례\n", md_table(res["timing"])]
    (OUT_DIR / "stage2_report.md").write_text("\n".join(md), encoding="utf-8")


if __name__ == "__main__":
    r = run()
    pd.set_option("display.width", 250, "display.max_columns", 30)
    print(r["labels"][["자산", "라벨", "확정", "미확정(끝부분)", "사건 비율", "겹치지 않는 표본(≈확정/기간)"]].to_string())
    print(f"\n→ {OUT_DIR}")
    sys.exit(0)
