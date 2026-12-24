"""장 시작 전(8:00~8:50) 넥스트레이드 프리마켓 점검. 관찰용이며 매수 신호로 검증되지 않았다.
  python -m theme_lab.premarket --urls             받을 네이버 주소 목록(Firecrawl로 받는다)
  python -W ignore -m theme_lab.premarket 파일...   섹터·종목 정리 후 research/theme_lab/premarket/YYYY-MM-DD.json 저장
  맨 앞에 --test 를 붙이면 장중 자료로 계산만 해 보고 저장하지 않는다.
네이버 시세의 overMarketPriceInfo(넥스트레이드 가격)를 쓴다. 오늘 9시 전에 체결된 종목만 센다.
프리마켓은 거래가 적어 한두 건 체결로도 크게 움직인다. 거래대금이 1억 원 미만인 종목은 뺀다.
분류표 종목만 본다. 분류표 밖 종목은 넥스트레이드 누리집 상위 20개로 따로 본다."""
from __future__ import annotations

import json
import re
import statistics as st
import sys
from pathlib import Path

from .data import OUT
from .intraday import kr_map, num, urls
from .stages import NO_THEME

DIR = OUT / "premarket"
FLOOR = 1.0  # 억 원


def load(paths: list[str], test: bool) -> tuple[str, dict, int]:
    """(기준 시각, 종목별 프리마켓 시세, 받은 종목 수)."""
    seen, rows, times = set(), {}, []
    for p in paths:
        t = Path(p).read_text()
        try:
            t = json.loads(t)["markdown"]
        except (ValueError, KeyError, TypeError):
            pass
        m = re.search(r'\{"pollingInterval".*\}', t, re.S)
        if not m:
            continue
        j = json.loads(m.group(0))
        times.append(j["time"])
        day = f"{j['time'][:4]}-{j['time'][4:6]}-{j['time'][6:8]}"
        for d in j["datas"]:
            if d["itemCode"] in ("KOSPI", "KOSDAQ"):
                continue
            seen.add(d["itemCode"])
            o = d.get("overMarketPriceInfo") or {}
            at, tv = o.get("localTradedAt") or "", num(o.get("accumulatedTradingValueRaw")) / 1e8
            if at.startswith(day) and (test or at[11:16] < "09:00") and tv >= FLOOR:
                rows[d["itemCode"]] = {"name": d["stockName"], "pct": num(o["fluctuationsRatio"]), "tv": round(tv, 1), "at": at[11:16]}
    if not times or len({t[:8] for t in times}) != 1:
        raise SystemExit("시세가 없거나 날짜가 섞였다: " + str(sorted(set(times))))
    return max(times), rows, len(seen)


def compute(stamp: str, rows: dict) -> dict:
    mean, themes = st.mean(r["pct"] for r in rows.values()), []
    for theme, g in kr_map().groupby("theme"):
        x = sorted((rows[c] for c in g["code"] if c in rows), key=lambda r: -r["pct"])
        if theme == NO_THEME or len(x) < 3:
            continue
        pct = [r["pct"] for r in x]
        themes.append({"theme": theme, "n": len(x), "of": len(g), "pct": round(st.mean(pct), 2), "excess": round(st.mean(pct) - mean, 2),
                       "exTop": round(st.mean(pct[1:]) - mean, 2), "up": round(100 * sum(p > 0 for p in pct) / len(pct)),
                       "tv": round(sum(r["tv"] for r in x), 1), "top": [[r["name"], r["pct"], r["tv"]] for r in x[:3]]})
    themes.sort(key=lambda t: -t["excess"])
    return {"time": stamp, "n": len(rows), "mean": round(mean, 2), "up": sum(r["pct"] > 0 for r in rows.values()),
            "down": sum(r["pct"] < 0 for r in rows.values()), "themes": themes, "stocks": rows}


def main(args: list[str]) -> None:
    test = args[:1] == ["--test"]
    stamp, rows, seen = load(args[test:], test)
    want = len(set(kr_map()["code"]))
    if seen < 0.9 * want:
        raise SystemExit(f"자료가 모자라 저장하지 않는다: 시세 {seen}/{want}")
    if len(rows) < 30:
        raise SystemExit(f"오늘 프리마켓 체결이 거의 없다(휴장일이거나 시간이 맞지 않음): {len(rows)}종목, 시각 {stamp}")
    r = compute(stamp, rows)
    if not test:
        DIR.mkdir(parents=True, exist_ok=True)
        (DIR / f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}.json").write_text(json.dumps(r, ensure_ascii=False, separators=(",", ":")))
    print("[시험: 장중 가격, 저장 안 함]" if test else "[프리마켓]", "시각", stamp, "거래", r["n"], "평균", r["mean"], "상승", r["up"], "하락", r["down"])
    show = r["themes"][:8] + r["themes"][-4:] if len(r["themes"]) > 12 else r["themes"]
    for t in show:
        print(t["theme"], f"{t['n']}/{t['of']}", t["pct"], "초과", t["excess"], "1등빼면", t["exTop"], f"상승{t['up']}%", f"대금{t['tv']}억", t["top"])
    by = lambda k: [[c, x["name"], x["pct"], x["tv"]] for c, x in sorted(rows.items(), key=k)[:15]]
    print("거래대금 상위", by(lambda i: -i[1]["tv"]))
    big = {c: x for c, x in rows.items() if x["tv"] >= 5}
    line = lambda s: [[c, x["name"], x["pct"], x["tv"]] for c, x in sorted(big.items(), key=lambda i: s * i[1]["pct"])[:12]]
    print("상승 상위(5억 원 이상)", line(-1))
    print("하락 상위(5억 원 이상)", line(1))


if __name__ == "__main__":
    if sys.argv[1:] == ["--urls"]:
        print("\n".join(u for u in urls() if "/stock/" in u))
    else:
        main(sys.argv[1:])
