"""장중 주도 섹터·종목 점검. 관찰용이며 매수 신호로 검증되지 않았다.
  python -m theme_lab.intraday --urls             받을 네이버 주소 목록(셸에서는 막혀 있어 Firecrawl 등으로 받는다)
  python -W ignore -m theme_lab.intraday 파일...   받은 파일로 계산하고 research/theme_lab/intraday/YYYY-MM-DD-HHMM.json 저장
찾기는 시장 전체 상승률 순위, 섹터 비교는 분류표(theme_map.csv + theme_map_extra.csv)로 한다. 분류표 밖 종목은 '신규'로 따로 모은다.
주도 후보(2026-12-24에 정한 처음 기준, 결과를 보고 바꾸지 않는다): 거래된 종목 3개 이상, 상승 비율 70% 이상,
  가장 많이 오른 종목을 빼도 전체 평균보다 강함, 거래대금 비중이 최근 20거래일 비중 이상.
신규 기준: 상승률 5% 이상, 거래대금 10시 30분 전 30억 원, 이후 100억 원 이상. 우선주·스팩·ETF 제외.
공식 가설 채점은 종가로 theme_lab.daily가 한다. 여기 숫자는 중간 점검이다."""
from __future__ import annotations

import json
import re
import statistics as st
import sys
from pathlib import Path

from .data import OUT, load_map_all
from .stages import NO_THEME

DIR = OUT / "intraday"
API = "https://polling.finance.naver.com/api/realtime/domestic/"
LIST = "https://m.stock.naver.com/api/stocks/up/{}?page={}&pageSize=100"
SKIP = re.compile(r"(우|우[A-C]|스팩\d*호?|스팩)$")


def kr_map():
    m = load_map_all()
    return m[m["market"] == "kr"]


def urls() -> list[str]:
    codes = sorted(set(kr_map()["code"]))
    out = [API + "index/KOSPI,KOSDAQ"]
    out += [API + "stock/" + ",".join(codes[i:i + 110]) for i in range(0, len(codes), 110)]
    return out + [LIST.format(m, p) for m in ("KOSPI", "KOSDAQ") for p in (1, 2)]


def num(v) -> float:
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return 0.0


def load(paths: list[str]) -> tuple[dict, dict, dict, list[str]]:
    """받은 파일 → (지수, 분류표 시세, 상승률 순위, 시각). 같은 종목이 두 번 있으면 늦은 시각을 쓴다."""
    docs = []
    for p in paths:
        t = Path(p).read_text()
        try:
            t = json.loads(t)["markdown"]
        except (ValueError, KeyError, TypeError):
            pass
        m = re.search(r'\{"(pollingInterval|stockListSortType)".*\}', t, re.S)
        if m:
            docs.append(json.loads(m.group(0)))
    index, quotes, movers, times = {}, {}, {}, []
    for j in sorted(docs, key=lambda x: x.get("time", "")):
        if "pollingInterval" in j:
            times.append(j["time"])
        for d in j.get("datas") or j.get("stocks") or []:
            row = {"name": d["stockName"], "pct": num(d.get("fluctuationsRatioRaw", d["fluctuationsRatio"])),
                   "tv": num(d.get("accumulatedTradingValueRaw")) / 1e8, "at": d["localTradedAt"][:16], "status": d["marketStatus"]}
            if d["itemCode"] in ("KOSPI", "KOSDAQ"):
                index[d["itemCode"]] = row | {"close": num(d["closePrice"])}
            elif "stocks" in j:
                if d.get("stockEndType") == "stock" and not SKIP.search(d["stockName"]):
                    movers[d["itemCode"]] = row
            else:
                quotes[d["itemCode"]] = row
    return index, quotes, movers, times


def usual_share() -> dict[str, float]:
    """종목별 최근 20거래일 평균 거래대금(억 원)."""
    from .daily import load_days, panel
    tv = panel(load_days("kr"), "kr")["tv"].tail(20)
    return (tv.mean() / 1e8).dropna().to_dict()


def compute(index: dict, quotes: dict, movers: dict, stamp: str, base: dict[str, float]) -> dict:
    live = {c: q for c, q in quotes.items() if q["tv"] > 0}
    mean = st.mean(q["pct"] for q in live.values())
    m = kr_map()
    both = [c for c in live if c in base]
    now_all, base_all = sum(live[c]["tv"] for c in both), sum(base[c] for c in both)
    themes = []
    for theme, g in m.groupby("theme"):
        rows = sorted(((live[c]["name"], live[c]["pct"], live[c]["tv"], c) for c in g["code"] if c in live), key=lambda r: -r[1])
        if len(rows) < 3:
            continue
        pct = [r[1] for r in rows]
        b = sum(base.get(r[3], 0) for r in rows)
        t = sum(r[2] for r in rows if r[3] in base)
        ratio = (t / now_all) / (b / base_all) if b and now_all else None
        x = {"theme": theme, "n": len(rows), "of": len(g), "pct": round(st.mean(pct), 2), "excess": round(st.mean(pct) - mean, 2),
             "exTop": round(st.mean(pct[1:]) - mean, 2), "up": round(100 * sum(p > 0 for p in pct) / len(pct)),
             "tv": round(sum(r[2] for r in rows)), "tvShare": None if ratio is None else round(ratio, 2),
             "top": [[n, p, round(v)] for n, p, v, _ in rows[:3]], "lead": [[n, p, round(v)] for n, p, v, _ in sorted(rows, key=lambda r: -r[2])[:3]]}
        x["cand"] = theme != NO_THEME and x["up"] >= 70 and x["exTop"] > 0 and (x["tvShare"] or 0) >= 1
        themes.append(x)
    themes.sort(key=lambda x: -x["excess"])
    floor, known = (30 if stamp[8:12] < "1030" else 100), set(m["code"])
    big = sorted(((c, q) for c, q in movers.items() if q["pct"] >= 5 and q["tv"] >= floor), key=lambda r: -r[1]["pct"])
    row = lambda c, q: [c, q["name"], q["pct"], round(q["tv"])]
    return {"time": stamp, "index": index, "n": len(live), "mean": round(mean, 2), "up": sum(q["pct"] > 0 for q in live.values()),
            "down": sum(q["pct"] < 0 for q in live.values()), "floor": floor, "themes": themes,
            "known": [row(c, q) for c, q in big if c in known], "new": [row(c, q) for c, q in big if c not in known]}


def main(paths: list[str]) -> None:
    index, quotes, movers, times = load(paths)
    if not quotes or len({t[:8] for t in times}) != 1:
        raise SystemExit("시세가 없거나 날짜가 섞였다: " + str(sorted(set(times))))
    stamp = max(times)
    if {q["status"] for q in quotes.values()} == {"PREOPEN"}:
        raise SystemExit("아직 개장 전이다: " + stamp)
    want = len(set(kr_map()["code"]))
    if len(quotes) < 0.9 * want or not movers:
        raise SystemExit(f"자료가 모자라 저장하지 않는다: 시세 {len(quotes)}/{want}, 순위 {len(movers)}")
    day = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
    if not any(q["at"].startswith(day) for q in index.values()):
        raise SystemExit("오늘 지수 시세가 아니다(휴장일일 수 있음): " + str(index))
    r = compute(index, quotes, movers, stamp, usual_share())
    DIR.mkdir(parents=True, exist_ok=True)
    old = [json.loads(p.read_text()) for p in sorted(DIR.glob(day + "-*.json"))]
    (DIR / f"{day}-{stamp[8:12]}.json").write_text(json.dumps(r, ensure_ascii=False, separators=(",", ":")))
    print("시각", stamp, "지수", {k: (v["close"], v["pct"], v["at"]) for k, v in index.items()})
    print("시세", len(quotes), "거래", r["n"], "평균", r["mean"], "상승", r["up"], "하락", r["down"])
    prev = [(o["time"][8:12], {t["theme"]: t for t in o["themes"]}) for o in old if o["time"] < stamp]
    for t in r["themes"]:
        hist = " ".join(f"{h}:{p[t['theme']]['excess']:+}{'*' if p[t['theme']]['cand'] else ''}" for h, p in prev if t["theme"] in p)
        print("★" if t["cand"] else " ", t["theme"], f"{t['n']}/{t['of']}", t["pct"], "초과", t["excess"], "1등빼면", t["exTop"], f"상승{t['up']}%",
              f"대금{t['tv']}억 비중x{t['tvShare']}", "앞선 점검", hist or "-", t["top"], "대금상위", t["lead"])
    print("분류표 안 급등", r["known"][:25])
    print("신규(분류표 밖) 급등", r["new"][:30])
    brief = OUT / "briefs" / f"{day}.json"
    if brief.exists():
        now, b = {t["theme"]: t["excess"] for t in r["themes"]}, json.loads(brief.read_text())
        print("가설", [(c["theme"], c["dir"], now.get(c["theme"])) for c in b["calls"] if c["market"] == "kr"])
        print("싹 비교", [(t, now.get(t)) for t in b["stageOnly"]["kr"]])


if __name__ == "__main__":
    if sys.argv[1:] == ["--urls"]:
        print("\n".join(urls()))
    else:
        main(sys.argv[1:])
