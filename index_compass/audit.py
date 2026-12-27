"""1단계 데이터 감사: 개발 자료(data/dev)와 수집 메타만 읽어 표를 만든다.

봉인 자료는 읽지 않는다(봉인 구간은 수집 메타의 행 수·마지막 날짜만 표시).
결측률 분모 = 평가 구간의 예정 거래일 수(거래소 달력). 빈 값은 채우지 않는다.

산출물 (index_compass/reports/stage1/):
  prices_audit.csv      6개 가격 계열 감사표
  signals_audit.csv     신호·현금·파생 지표 사용 가능 여부
  crosscheck.csv        출처 간 대조
  abnormal_moves.csv    |일간 수익률| 기준 초과일 (사람 확인용)
  missing_dates.csv     예정 거래일인데 행이 없는 날과 사유
  stage1_audit.md       위 표를 묶은 보고서 + 통과 여부
  config_snapshot.yaml  실행 당시 설정 사본
  run_info.json         git 커밋, 실행 시각, 라이브러리 버전, 표 해시

실행:  python -m index_compass.audit
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from .calendars import sessions
from .guard import read_dev_csv
from .settings import CONFIG_PATH, ROOT, all_series, dev_end, dev_start, load_config, path_of

OUT_DIR = ROOT / "reports" / "stage1"


# ------------------------------------------------------------------ 공통
def load_meta() -> dict:
    out = {}
    d = path_of("meta")
    if d.exists():
        for p in sorted(d.glob("*.json")):
            with open(p, encoding="utf-8") as f:
                m = json.load(f)
            out[m["file_id"]] = m
    return out


def bond_market_holidays(dates: pd.DatetimeIndex) -> pd.Series:
    """미 채권시장(SIFMA)만 쉬고 NYSE는 여는 날: 콜럼버스데이, 재향군인의 날."""
    d = pd.DatetimeIndex(dates)
    columbus = (d.month == 10) & (d.weekday == 0) & (d.day >= 8) & (d.day <= 14)
    vet = (d.month == 11) & (
        ((d.day == 11) & (d.weekday < 5)) | ((d.day == 10) & (d.weekday == 4)) | ((d.day == 12) & (d.weekday == 0)))
    return pd.Series(columbus | vet, index=d)


def window_for(df: pd.DataFrame, cal: str):
    """평가 구간 = [max(dev_start, 계열 첫 날짜), dev_end]."""
    first = df.index.min()
    w_start = max(dev_start(), first) if len(df) else dev_start()
    exp = sessions(cal, w_start, dev_end())
    return w_start, exp


def longest_stale_runs(close: pd.Series, min_run: int) -> list[tuple[str, int]]:
    same = close.diff().eq(0)
    runs, start, n = [], None, 0
    for d, s in same.items():
        if s:
            n += 1
            start = start or d
        else:
            if n + 1 >= min_run:
                runs.append((start.date().isoformat(), n + 1))
            start, n = None, 0
    if n + 1 >= min_run:
        runs.append((start.date().isoformat(), n + 1))
    return runs


# ------------------------------------------------------------------ 가격 6종
def audit_price(sid: str, spec: dict, meta: dict, cfg: dict, missing_rows: list, abn_rows: list) -> dict:
    a = cfg["audit"]
    m = meta.get(sid, {})
    row = {"자산": sid, "이름": spec["name"], "출처": f"{m.get('src')}:{m.get('symbol')}",
           "수집일(UTC)": m.get("collected_at_utc"), "통화·단위": f"{spec['currency']}·{spec['unit']}",
           "달력·시간대": f"{spec['calendar']}", "지수 유형·조정 방식": spec["index_type"]}
    if m.get("status") != "ok":
        row.update({"판정": "보류", "비고": f"수집 실패: {m.get('error', '메타 없음')}"})
        return row
    df = read_dev_csv(sid)
    df = df[df.index >= pd.Timestamp(load_config()["collect_start_date"])]
    w_start, exp = window_for(df, spec["calendar"])
    in_w = df[(df.index >= w_start) & (df.index <= dev_end())]
    idx = in_w.index
    dup = int(idx.duplicated().sum())
    uniq = idx.unique()
    missing = exp.difference(uniq)
    extra = uniq.difference(exp)
    close = in_w["Close"]
    nan_close = int(close.isna().sum())
    nonpos = int((close <= 0).sum())
    c = close.dropna()
    c = c[~c.index.duplicated(keep="last")]
    ret = c.pct_change()
    abn = ret[ret.abs() > a["abnormal_abs_return"]]
    for d, r in abn.items():
        # 원본 가격은 커밋하지 않으므로 수익률만 남긴다
        abn_rows.append({"자산": sid, "날짜": d.date().isoformat(), "일간수익률": round(float(r), 4)})
    stale = longest_stale_runs(c, a["stale_run_days"])
    for d in missing:
        missing_rows.append({"계열": sid, "날짜": d.date().isoformat(), "사유": "출처에 행 없음"})
    for d in extra:
        missing_rows.append({"계열": sid, "날짜": d.date().isoformat(), "사유": "달력상 휴장일인데 행 있음"})
    has_open = "Open" in in_w and in_w["Open"].notna().any()
    open_rate = float(in_w["Open"].notna().mean()) if has_open else 0.0
    open_eq = float((in_w["Open"] == in_w["Close"]).mean()) if has_open else None
    miss_rate = (len(missing) + nan_close) / len(exp) if len(exp) else np.nan
    adj_note = ""
    if sid == "XLV":
        adj_note = xlv_adjustment_check(in_w, m)
    ub = "; ".join(f"{t['unit_break']} (경계 비율 {t['ratio']:.3f})" if t.get("ratio") else t["unit_break"]
                   for t in m.get("transforms", []))
    problems = []
    if dup: problems.append(f"중복 {dup}")
    if nonpos: problems.append(f"0 이하 {nonpos}")
    if miss_rate > a["max_missing_rate"]: problems.append(f"결측률 {miss_rate:.2%} > {a['max_missing_rate']:.2%}")
    if "판단 불가" in ub: problems.append("단위 경계 판단 불가")
    row.update({
        "원자료 시작일": m.get("first_date"), "개발 종료일": m.get("last_dev_date"),
        "평가 구간": f"{w_start.date()}~{dev_end().date()}",
        "예정 거래일": len(exp), "실제 행(구간)": len(idx), "중복": dup,
        "결측일": len(missing), "종가 NaN": nan_close, "결측률": round(miss_rate, 5),
        "휴장일 행": len(extra), "0 이하": nonpos,
        f"|r|>{a['abnormal_abs_return']:.0%}": len(abn),
        f"동일종가 {a['stale_run_days']}일+": len(stale),
        "시가 보유율": round(open_rate, 4), "시가=종가 비율": None if open_eq is None else round(open_eq, 4),
        "봉인 행(메타)": m.get("rows_sealed"), "봉인 마지막일(메타)": m.get("last_sealed_date"),
        "단위 경계": ub or "-", "조정 확인": adj_note or "-",
        "판정": "통과" if not problems else "확인 필요", "비고": "; ".join(problems) or "-",
    })
    return row


def xlv_adjustment_check(df: pd.DataFrame, m: dict) -> str:
    if "AdjClose" not in df:
        return "수정종가 없음 → 총수익 계산 불가"
    ratio = (df["AdjClose"] / df["Close"]).dropna()
    steps = ratio.pct_change().abs()
    n_steps = int((steps > 1e-5).sum())
    info = m.get("source_info", {})
    divs = [d for d, _ in info.get("dividends", []) if d <= dev_end().date().isoformat()]
    splits = [s for s in info.get("splits", []) if s[0] <= dev_end().date().isoformat()]
    return (f"배당 이벤트 {len(divs)}건, 수정비율 변화일 {n_steps}일, 분할 {len(splits)}건"
            f"{' ' + str(splits) if splits else ''}. 총수익은 AdjClose, 가격수익은 Close")


# ------------------------------------------------------------------ 대조
def crosscheck(sid: str, meta: dict, tol: float) -> list[dict]:
    rows = []
    for fid, m in meta.items():
        if m.get("series") != sid or m.get("primary") or m.get("status") != "ok":
            continue
        a = read_dev_csv(sid)["Close"].dropna()
        b = read_dev_csv(fid)["Close"].dropna()
        a, b = a[~a.index.duplicated()], b[~b.index.duplicated()]
        j = pd.concat([a, b], axis=1, keys=["a", "b"], sort=True).dropna()
        j = j[j.index >= dev_start()]
        if j.empty:
            rows.append({"계열": sid, "대조 출처": f"{m['src']}:{m['symbol']}", "겹친 날": 0, "판정": "겹침 없음"})
            continue
        r = j["b"] / j["a"]
        diff = (r - 1).abs()
        only_a = a[a.index >= max(dev_start(), b.index.min())].index.difference(b.index)
        rows.append({
            "계열": sid, "대조 출처": f"{m['src']}:{m['symbol']}", "겹친 날": len(j),
            "겹침 구간": f"{j.index.min().date()}~{j.index.max().date()}",
            "비율 중앙값(대조/주)": round(float(r.median()), 5),
            "|차이| 99%": round(float(diff.quantile(0.99)), 5),
            f"|차이|>{tol:.1%} 일수": int((diff > tol).sum()),
            "주 출처에만 있는 날": len(only_a),
            "판정": "일치" if (diff > tol).mean() < 0.01 and abs(r.median() - 1) < tol else "차이 큼(확인)",
        })
    return rows


# ------------------------------------------------------------------ 신호·현금
def audit_signal(sid: str, spec: dict, meta: dict, cfg: dict, missing_rows: list) -> dict:
    m = meta.get(sid, {})
    rule = cfg["publish_rules"].get(spec.get("publish", ""), {})
    pub = (f"{rule.get('type')}" + (f" +{rule['lag_bdays']}영업일 {rule['time']} {rule['tz']}"
                                    if rule.get("type") == "lagged" else f" {rule.get('calendar')}"))
    row = {"지표": sid, "이름": spec["name"], "구분": spec["role"], "출처": f"{m.get('src')}:{m.get('symbol')}",
           "단위": spec.get("unit"), "공개 시점 가정": pub, "수집일(UTC)": m.get("collected_at_utc")}
    if m.get("status") != "ok":
        alt = "; ".join(f"{k}: {v.get('status')}" for k, v in meta.items()
                        if v.get("series") in (sid, f"{sid}_SUB") and k != sid)
        row.update({"사용 가능": "보류", "대체·사유": f"수집 실패({m.get('error', '메타 없음')})"
                    + (f"; 대체 후보 {alt}" if alt else "")})
        return row
    s = read_dev_csv(sid)["Close"]
    s = s[~s.index.duplicated(keep="last")]
    w_start, exp = window_for(s.to_frame(), spec["calendar"])
    obs = s[(s.index >= w_start)].dropna().index
    missing = exp.difference(obs)
    explained = int(bond_market_holidays(missing).sum()) if spec["calendar"] == "XNYS" and m["src"] == "fred" else 0
    for d in missing:
        reason = "채권시장 휴장(콜럼버스·재향군인)" if explained and bond_market_holidays(pd.DatetimeIndex([d])).iloc[0] \
            else "출처에 값 없음"
        missing_rows.append({"계열": sid, "날짜": d.date().isoformat(), "사유": reason})
    rate = (len(missing) - explained) / len(exp) if len(exp) else np.nan
    covers = s.dropna().index.min() <= dev_start() + pd.Timedelta(days=7)
    usable = "가능" if covers and rate < 0.02 else ("부분(시작일 이후)" if rate < 0.02 else "확인 필요")
    reason = "-"
    if not covers:
        reason = f"{s.dropna().index.min().date()} 시작 → 그 전 구간은 이 지표 없이(채우지 않음) 별도 모델"
    extra = ""
    if spec.get("quote") == "discount":
        extra = "할인율 → 채권등가수익률 변환(cash.discount_to_bey), 휴일 포함 경과일 이자"
    row.update({"시작일": s.dropna().index.min().date().isoformat(), "개발 종료일": m.get("last_dev_date"),
                "평가 구간 예정일": len(exp), "관측일": len(obs), "결측일": len(missing),
                "휴장으로 설명": explained, "설명 안 된 결측률": round(rate, 5),
                "봉인 행(메타)": m.get("rows_sealed"),
                "사용 가능": usable, "대체·사유": reason if not extra else f"{reason}; {extra}",
                "비고": spec.get("note", "-")})
    return row


def audit_derived(cfg: dict, price_rows: list[dict], meta: dict) -> list[dict]:
    ok = {r["자산"]: r for r in price_rows if r.get("판정") in ("통과", "확인 필요")}
    out = []
    for did, spec in cfg["derived"].items():
        if "needs" in spec:
            starts = []
            for n in spec["needs"]:
                if n not in ok:
                    starts = None
                    break
                starts.append(pd.Timestamp(meta[n]["first_date"]))
            out.append({"지표": did, "이름": spec["name"], "구분": "derived",
                        "출처": "+".join(spec["needs"]) + " 종가 비율(공통 판단 시각 기준 as-of)",
                        "시작일": max(starts).date().isoformat() if starts else None,
                        "사용 가능": "가능" if starts else "보류",
                        "대체·사유": "-" if starts else "구성 계열 미수집"})
        else:
            n = spec["needs_obs"]
            firsts = {}
            for sid in cfg["assets"]:
                if sid in ok:
                    s = read_dev_csv(sid)["Close"].dropna()
                    firsts[sid] = s.index[n - 1].date().isoformat() if len(s) >= n else None
            out.append({"지표": did, "이름": spec["name"], "구분": "derived",
                        "출처": f"각 자산 종가, 최소 {n}개 관측",
                        "시작일": json.dumps(firsts, ensure_ascii=False),
                        "사용 가능": "가능" if firsts and all(firsts.values()) else "보류",
                        "대체·사유": "-"})
    return out


# ------------------------------------------------------------------ 실행
def git_info() -> dict:
    def run(*a):
        try:
            return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:  # noqa: BLE001
            return None
    return {"commit": run("rev-parse", "HEAD"), "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty_files": len((run("status", "--porcelain", "--", ".") or "").splitlines())}


def table_hash(df: pd.DataFrame) -> str:
    drop = [c for c in df.columns if "수집일" in c]
    return hashlib.sha256(df.drop(columns=drop).to_csv(index=False).encode()).hexdigest()[:16]


def md_table(df: pd.DataFrame) -> str:
    if df.empty:
        return "_(없음)_\n"
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join("" if pd.isna(v) else str(v).replace("|", "/") for v in r) + " |")
    return "\n".join(lines) + "\n"


def run_audit(write: bool = True) -> dict:
    cfg = load_config()
    meta = load_meta()
    series = all_series(cfg)
    missing_rows, abn_rows = [], []
    price_rows = [audit_price(sid, spec, meta, cfg, missing_rows, abn_rows)
                  for sid, spec in series.items() if spec["role"] == "assets"]
    cross = []
    for sid in cfg["assets"]:
        if meta.get(sid, {}).get("status") == "ok":
            cross += crosscheck(sid, meta, cfg["audit"]["crosscheck_tolerance"])
    for sid in list(cfg["signals"]) + list(cfg["cash"]):
        if meta.get(sid, {}).get("status") == "ok":
            cross += crosscheck(sid, meta, cfg["audit"]["crosscheck_tolerance"])
    sig_rows = [audit_signal(sid, spec, meta, cfg, missing_rows)
                for sid, spec in series.items() if spec["role"] in ("signals", "cash")]
    sig_rows += audit_derived(cfg, price_rows, meta)

    prices = pd.DataFrame(price_rows)
    signals = pd.DataFrame(sig_rows)
    crossdf = pd.DataFrame(cross)
    abn = pd.DataFrame(abn_rows)
    miss = pd.DataFrame(missing_rows)

    n_price_ok = int((prices["판정"] == "통과").sum())
    stage_pass = n_price_ok == len(prices) and bool(meta)
    hashes = {"prices": table_hash(prices), "signals": table_hash(signals),
              "crosscheck": table_hash(crossdf) if len(crossdf) else None}
    result = dict(prices=prices, signals=signals, crosscheck=crossdf, abnormal=abn, missing=miss,
                  stage_pass=stage_pass, hashes=hashes, n_price_ok=n_price_ok)
    if write:
        write_outputs(result, cfg)
    return result


def write_outputs(res: dict, cfg: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for k, fn in [("prices", "prices_audit.csv"), ("signals", "signals_audit.csv"),
                  ("crosscheck", "crosscheck.csv"), ("abnormal", "abnormal_moves.csv"),
                  ("missing", "missing_dates.csv")]:
        res[k].to_csv(OUT_DIR / fn, index=False, encoding="utf-8-sig")
    shutil.copy(CONFIG_PATH, OUT_DIR / "config_snapshot.yaml")
    import exchange_calendars
    info = {"run_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "git": git_info(),
            "python": sys.version.split()[0], "pandas": pd.__version__,
            "exchange_calendars": exchange_calendars.__version__,
            "dev_end_date": cfg["dev_end_date"], "table_hashes": res["hashes"],
            "stage_pass": res["stage_pass"]}
    with open(OUT_DIR / "run_info.json", "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    p, s = res["prices"], res["signals"]
    abn = res["abnormal"]
    md = [f"# Index Compass 1단계 데이터 감사\n",
          f"- 실행(UTC): {info['run_at_utc']} / git {info['git']['commit']} ({info['git']['branch']}, "
          f"index_compass 미커밋 변경 {info['git']['dirty_files']}개)",
          f"- 개발 구간: {cfg['dev_start_date']} ~ {cfg['dev_end_date']} (봉인 자료는 읽지 않음, 행 수만 메타에서 표시)",
          f"- 결측률 분모: 평가 구간의 거래소 예정 거래일 수 (exchange_calendars {info['exchange_calendars']})",
          f"- 표 해시: {res['hashes']} (같은 원자료로 다시 돌리면 같아야 함)",
          f"- **1단계 판정: {'통과' if res['stage_pass'] else '미통과'}** "
          f"(가격 6종 중 통과 {res['n_price_ok']}개)\n",
          "## 1. 가격 6종\n", md_table(p),
          "\n## 2. 신호·현금·파생 지표\n", md_table(s),
          "\n## 3. 출처 간 대조\n", md_table(res["crosscheck"]),
          f"\n## 4. 비정상 변동 (|일간 수익률| > {cfg['audit']['abnormal_abs_return']:.0%}) — 사람이 사건과 대조\n",
          md_table(abn.sort_values(["자산", "날짜"]) if len(abn) else abn),
          "\n## 5. 결측·휴장일 행 요약\n",
          md_table(res["missing"].groupby(["계열", "사유"]).size().reset_index(name="일수")
                   if len(res["missing"]) else res["missing"]),
          "\n전체 날짜 목록은 missing_dates.csv.\n"]
    (OUT_DIR / "stage1_audit.md").write_text("\n".join(md), encoding="utf-8")


if __name__ == "__main__":
    r = run_audit()
    pd.set_option("display.width", 250, "display.max_columns", 40)
    print(r["prices"][["자산", "출처", "예정 거래일", "실제 행(구간)", "결측률", "휴장일 행", "판정", "비고"]])
    print(r["signals"][["지표", "출처", "시작일", "사용 가능", "대체·사유"]])
    print(f"\n1단계 판정: {'통과' if r['stage_pass'] else '미통과'}  → {OUT_DIR}")
