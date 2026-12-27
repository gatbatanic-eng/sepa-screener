"""1단계 수집: 원자료를 받아 '수집 단계에서' 개발/봉인으로 나눠 저장한다.

  data/dev/<ID>.csv            주 출처, dev_end_date 이하
  data/dev/<ID>__<src>.csv     대조용 출처, dev_end_date 이하
  data/sealed/<같은 이름>.csv   dev_end_date 초과 (개발 코드는 읽을 수 없음)
  data/meta/<같은 이름>.json    출처·수집일·단위·시간대·행 수·변환 내역·실패 사유

봉인 파일은 쓰기만 한다(읽지 않는다). 메타에는 봉인 구간의 행 수와 마지막 날짜만 적는다.

실행:  python -m index_compass.collect            (전체)
       python -m index_compass.collect KOSPI VIX  (일부)
"""
from __future__ import annotations

import json
import sys
import traceback
from datetime import datetime, timezone

import pandas as pd

from .settings import all_series, dev_end, load_config, path_of
from .sources import fetch, fix_unit_break


def file_id(sid: str, k: int, src: dict) -> str:
    return sid if k == 0 else f"{sid}__{src['src']}"


def split_and_save(df: pd.DataFrame, fid: str) -> dict:
    cut = dev_end()
    dev, sealed = df[df.index <= cut], df[df.index > cut]
    dev_dir, sealed_dir = path_of("dev"), path_of("sealed")
    dev_dir.mkdir(parents=True, exist_ok=True)
    sealed_dir.mkdir(parents=True, exist_ok=True)
    dev.to_csv(dev_dir / f"{fid}.csv", float_format="%.10g")
    sealed.to_csv(sealed_dir / f"{fid}.csv", float_format="%.10g")  # 쓰기만
    return {
        "rows_dev": int(len(dev)),
        "first_date": dev.index.min().date().isoformat() if len(dev) else None,
        "last_dev_date": dev.index.max().date().isoformat() if len(dev) else None,
        "rows_sealed": int(len(sealed)),
        "last_sealed_date": sealed.index.max().date().isoformat() if len(sealed) else None,
    }


def collect_one(sid: str, spec: dict, start: str) -> list[dict]:
    metas = []
    for k, src in enumerate(spec.get("sources", [])):
        fid = file_id(sid, k, src)
        meta = {
            "file_id": fid, "series": sid, "role": spec["role"], "primary": k == 0,
            "name": spec.get("name"), "src": src["src"], "symbol": src["symbol"],
            "unit": spec.get("unit"), "calendar": spec.get("calendar"),
            "publish_rule": spec.get("publish"),
            "collected_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "requested_start": start,
        }
        try:
            df, info = fetch(src["src"], src["symbol"], start)
            transforms = []
            if spec.get("unit_break") and "Close" in df:
                ub = spec["unit_break"]
                df, ubinfo = fix_unit_break(df, ub["date"], float(ub["factor"]))
                transforms.append(ubinfo)
            meta.update(status="ok", source_info=info, transforms=transforms, **split_and_save(df, fid))
            print(f"  OK   {fid:18s} {src['src']:5s} {src['symbol']:12s} dev {meta['rows_dev']:5d}행 "
                  f"{meta['first_date']}~{meta['last_dev_date']} | 봉인 {meta['rows_sealed']}행")
        except Exception as e:  # noqa: BLE001 — 실패도 기록한다
            meta.update(status="failed", error=f"{type(e).__name__}: {e}",
                        trace=traceback.format_exc(limit=2))
            print(f"  실패 {fid:18s} {src['src']:5s} {src['symbol']:12s} {e}")
        metas.append(meta)
    sub = spec.get("substitute")
    if sub:  # 정식 대체가 아닌 참고 계열 — 감사표에 '대체 후보'로만 표시
        metas += collect_one(f"{sid}_SUB", {**spec, "sources": [sub], "unit_break": None, "substitute": None,
                                            "role": spec["role"] + "_substitute"}, start)
    return metas


def main(argv: list[str]) -> int:
    cfg = load_config()
    start = cfg["collect_start_date"]
    meta_dir = path_of("meta")
    meta_dir.mkdir(parents=True, exist_ok=True)
    targets = all_series(cfg)
    if argv:
        targets = {k: v for k, v in targets.items() if k in argv}
    print(f"수집 시작: {len(targets)}개 계열, 요청 시작일 {start}, 봉인 경계 {cfg['dev_end_date']}")
    n_fail = 0
    for sid, spec in targets.items():
        for m in collect_one(sid, spec, start):
            n_fail += m["status"] != "ok"
            with open(meta_dir / f"{m['file_id']}.json", "w", encoding="utf-8") as f:
                json.dump(m, f, ensure_ascii=False, indent=1)
    print(f"수집 끝: 실패 {n_fail}건 (실패도 meta 에 기록됨)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
