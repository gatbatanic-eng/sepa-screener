"""'오늘' 화면 자료. (python -m theme_lab.today) → docs/today/data.json
시장 상태, 테마 순위, 8개 조건 통과 종목과 20거래일 보통 범위를 한 파일로 모은다. 저장소의 스냅샷과 research/theme_lab/expect.json만 쓴다.
범위는 새 자료에서도 맞는 것이 확인됐고(expect.py E2 합격), 과거 평균은 예측력이 확인되지 않아(E1·E3 불합격) 참고로만 싣는다. 매수 추천이 아니다."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from .daily import load_days, num1, panel, pct, summary
from .data import OUT, ROOT, load_map_all
from .expect import CELLS, H

DEST = ROOT / "docs" / "today" / "data.json"
CAREFUL = {"WATCH_EXIT", "TREND_BREAK", "FAST_FAIL"}
HOT = 1.25


def regime(rows: pd.DataFrame, market: str) -> bool | None:
    """대표 지수(한국 코스피, 미국 S&P500)가 200일선 위면 True. 세파 시장국면 RED가 곧 200일선 아래다."""
    x = rows[rows["market"] == "KOSPI"] if market == "kr" else rows
    r = x["regime"].dropna()
    return None if r.empty else r.mode().iloc[0] != "RED"


def regimes(rows: pd.DataFrame) -> dict:
    """시장(코스피·코스닥·미국)별 세파 시장국면과 권장 진입비중. 화면의 '근거'에 그대로 보인다."""
    out = {}
    for mk, f in rows.dropna(subset=["regime"]).groupby("market"):
        size = pd.to_numeric(f["sizeFactor"], errors="coerce").dropna() if "sizeFactor" in f else pd.Series(dtype=float)
        out[mk] = {"regime": f["regime"].mode().iloc[0], "size": None if size.empty else float(size.iloc[0])}
    return out


def index_line(market: str, session: str) -> dict | None:
    """대표 지수의 등락과 200일선까지 거리. 첫 번째가 상승장·하락장 판정에 쓰는 지수다. 못 받으면 비워 둔다."""
    codes = (("코스피", "KS11"), ("코스닥", "KQ11")) if market == "kr" else (("S&P500", "US500"),)
    try:
        import FinanceDataReader as fdr
        out = {}
        for name, code in codes:
            c = fdr.DataReader(code, str((pd.Timestamp(session) - pd.Timedelta(days=400)).date())).Close.dropna().loc[:session]
            if str(c.index[-1].date()) != session or len(c) < 200:
                return None
            out[name] = {"close": round(float(c.iloc[-1]), 2), "d1": pct(c.iloc[-1] / c.iloc[-2] - 1), "vs200": pct(c.iloc[-1] / c.tail(200).mean() - 1)}
        return out
    except Exception:  # noqa: BLE001 - 지수 표시는 보조 정보다
        return None


def label_of(r) -> str:
    if r["exitState"] in CAREFUL:
        return "조심"
    if r["exitState"] == "PROFIT_ALERT" or (r["sma50"] and r["close"] / r["sma50"] > HOT):
        return "과열"
    return "관심"


def build(market: str, tm: pd.DataFrame, ex: dict) -> dict:
    days = load_days(market)
    s = summary(market, tm, days)
    rows, d = days[s["session"]], panel(days, market)
    up = regime(rows, market)
    if up is None:
        raise ValueError(f"{market} {s['session']}: 시장국면이 없어 화면을 갱신하지 않는다")
    line = index_line(market, s["session"])
    if line and (next(iter(line.values()))["vs200"] > 0) != up:
        line = None                                                                # 판정과 어긋나는 지수 값은 싣지 않는다
    vol = d["ret"].rolling(60, min_periods=30).std().iloc[-1]
    th = {t["theme"]: t for t in s["themes"]}
    sub = tm[tm["market"] == market].set_index("code")
    e = ex["markets"][market]
    z = {int(k): v for k, v in e["rangeZ"].items()}
    stocks = []
    for code, r in rows[(rows["passAll"] == True) & (rows["status"] == "OK")].iterrows():  # noqa: E712
        t = sub["theme"].get(code, "")
        stage = (th.get(t) or {}).get("stage") or []
        ti = 0 if "LEAD" in stage else 1 if "SPROUT" in stage else 2
        near = r["high52wPosition"] >= -0.05
        cell = CELLS[(0 if up else 6) + ti * 2 + (0 if near else 1)]
        c = e["table"]["cells"][cell]
        v = vol.get(code)
        rng = {q: round(float(k * v * np.sqrt(H)) * 100, 1) for q, k in z.items()} if v is not None and np.isfinite(v) else None
        stocks.append({"code": code, "name": r["name"], "theme": t, "stage": "주도" if ti == 0 else "싹" if ti == 1 else None, "close": num1(r["close"], 2), "d1": pct(r["changePct"]),
                       "rs": num1(r["rsScore"], 0), "high": pct(r["high52wPosition"]), "vs50": pct(r["close"] / r["sma50"] - 1), "line50": num1(r["sma50"], 2), "label": label_of(r),
                       "range": rng, "past": {"cell": cell, "excess": c["excess"], "win": c["win"], "n": c["blocks"], "ci": c["ci"]}})
    order = {"관심": 0, "과열": 1, "조심": 2}
    stocks.sort(key=lambda x: (order[x["label"]], -x["past"]["excess"], -(x["rs"] or 0)))
    themes = sorted((t for t in s["themes"] if t["judged"]), key=lambda t: -(t["rs"] or 0))
    keep = ("theme", "n", "d1", "d5", "d20", "up", "rs", "rsChg", "stage", "days", "top")
    return {"session": s["session"], "up200": up, "regimes": regimes(rows), "index": line, "avg": s["avg"], "median": s["median"], "advance": round(100 * s["up"] / s["stocks"]), "count": s["stocks"],
            "above50": round(float((rows["close"] > rows["sma50"]).mean()) * 100), "regimeStats": e["regime"]["상승장" if up else "하락장"], "themes": [{k: t[k] for k in keep} for t in themes], "stocks": stocks}


def main() -> None:
    tm = load_map_all()
    ex = json.loads((OUT / "expect.json").read_text(encoding="utf-8"))
    checks = {m: {"range": [ex["markets"][m]["E2"]["inMid"], ex["markets"][m]["E2"]["inWide"]], "meanPass": ex["markets"][m]["E1"]["pass"], "rankPass": ex["markets"][m]["E3"]["pass"],
                  "passAll": ex["markets"][m]["table"]["parent"]} for m in ("kr", "us")}
    out = {"generatedAt": pd.Timestamp.now("Asia/Seoul").isoformat(timespec="minutes"), "horizon": H, "checks": checks, "markets": {m: build(m, tm, ex) for m in ("kr", "us")}}
    DEST.parent.mkdir(parents=True, exist_ok=True)
    DEST.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
