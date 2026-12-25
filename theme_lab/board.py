"""아침 시황 한 화면. 새로 움직이는 테마를 규칙으로 고르고, 이미 뜬 테마의 상태를 매기고, 페이지를 만든다.
  python -W ignore -m theme_lab.board                    계산·기록(research/theme_lab/board/오늘.json)하고 요약을 출력
  python -W ignore -m theme_lab.board --page 저장할.html   기록 + 글(research/theme_lab/board/notes/오늘.json)로 페이지를 만든다
저장소의 투자자별 순매수 기록과 미국 스냅샷만 쓴다. 관찰용이며 매수 신호로 검증되지 않았다.

고정 규칙(2026-12-25, 첫 기록 전에 정함. 결과를 보고 바꾸지 않는다). 상승률은 테마 종목 단순 평균 - 전체 종목 평균(%p)
  새로 움직이는 테마: 60일 <= 10, 20일 >= 3, 5일 >= 3, 그리고 (20일 외국인+기관 순매수가 거래대금의 2% 이상 또는 5일 거래 비중이 평소의 1.3배 이상).
    5일 순매수 비중이 큰 차례로 최대 3개. 없으면 없는 대로 둔다.
  이미 뜬 테마: 60일이 10을 넘는 테마 중 60일이 높은 4개와, 나머지 중 5일 순매수(또는 순매도) 금액이 가장 큰 1개. 상태는 state().
  채점: 기록한 날(또는 그 뒤 첫 거래일) 종가부터 5·20거래일의 전체 평균 대비 차이. 앞선 20거래일 안에 이미 센 테마는 다시 세지 않는다.
    비교 대상은 같은 날의 '이미 뜬 테마'다. 9시 넘어 쓴 기록(pilot)은 뺀다. 30건 전에는 판단하지 않는다.

글 파일 형식(숫자는 프로그램이 넣는다)
  {"headline": 한 문장, "sub": 한 문장, "market": [{"name","value","chg"}] 최대 4개,
   "us": {"line": 한 문장, "to": 한국에 닿는 길 한 문장}, "picks": {테마: {"conf": "중간|낮음", "why", "weak"}}, "hot": {테마: 한 줄},
   "checks": [{"what","right","wrong"}] 2~3개, "dates": [{"day","what"}], "sources": [{"title","url"}]}"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from html import escape
from pathlib import Path

import pandas as pd

from . import us_first as F
from .data import OUT, load_map_all
from .us_lead import KST, NAME, PAIRS, read, write

DIR = OUT / "board"
MAX60, MIN20, MIN5, NET20, X5, PICKS, HOT, MIN_N, GAP, ENOUGH = 10, 3, 3, 2.0, 1.3, 3, 4, 4, 20, 30


def state(r: dict) -> str:
    if r["net5"] <= -2 or r["r5"] <= -3:
        return "식는 중"
    if r["net5"] >= 2 and r["r5"] > 0:
        return "계속"
    if r["r20"] <= r["prev20"] - 5:
        return "힘 빠짐"
    return "거래만 과열" if r["x5"] >= 1.5 else "지켜보기"


def table(p: dict, member: dict[str, list[str]], names: dict[str, str]) -> dict[str, dict]:
    ret, tv, net = p["ret"], p["tv"], p["frgn"] + p["inst"]
    if len(ret) < 85:
        raise ValueError(f"시세가 {len(ret)}거래일뿐")
    c = lambda a, b=None: ((1 + ret.iloc[a:b].fillna(0)).prod() - 1) * 100
    c60, c20, c5, p20, c1 = c(-60), c(-20), c(-5), c(-25, -5), c(-1)
    whole = tv.drop(columns=[x for x in F.MEMORY if x in tv]).sum(axis=1)
    out = {}
    for t, m in member.items():
        m = [x for x in m if x in ret]
        if len(m) < MIN_N:
            continue
        s, d = tv[m].sum(axis=1), lambda x: float(x[m].mean() - x.mean())
        share = s / whole
        r = {"r60": d(c60), "r20": d(c20), "r5": d(c5), "d1": d(c1), "prev20": d(p20), "x5": float(share.tail(5).mean() / share.iloc[-80:-20].mean()),
             "net20": float(net[m].tail(20).sum().sum() / s.tail(20).sum() * 100), "net5": float(net[m].tail(5).sum().sum() / s.tail(5).sum() * 100),
             "won5": float(net[m].tail(5).sum().sum()), "solo": float(tv[m].tail(20).sum().max() / s.tail(20).sum() * 100), "big": names.get(tv[m].tail(20).sum().idxmax(), "")}
        w = net[m].tail(5).sum().sort_values(ascending=False)
        r["stocks"] = [{"code": x, "name": names.get(x, x), "r5": float(c5[x]), "d1": float(c1[x]), "won5": float(v)} for x, v in w.head(3).items()]
        out[t] = {k: round(v, 1) if isinstance(v, float) else v for k, v in r.items()} | {"codes": m}
        for x in out[t]["stocks"]:
            x.update({k: round(x[k], 1) for k in ("r5", "d1", "won5")})
    return out


def pick(tab: dict[str, dict]) -> list[str]:
    ok = [t for t, r in tab.items() if r["r60"] <= MAX60 and r["r20"] >= MIN20 and r["r5"] >= MIN5 and (r["net20"] >= NET20 or r["x5"] >= X5)]
    return sorted(ok, key=lambda t: -tab[t]["net5"])[:PICKS]


def hot(tab: dict[str, dict]) -> list[str]:
    o = sorted((t for t in tab if tab[t]["r60"] > MAX60), key=lambda t: -tab[t]["r60"])
    return o[:HOT] + sorted(o[HOT:], key=lambda t: -abs(tab[t]["won5"]))[:1]


def record(kr: dict, us: dict, tm: pd.DataFrame, now: datetime) -> dict:
    day = str(now.date())
    kr = {k: v[v.index < pd.Timestamp(day)] for k, v in kr.items()}              # 오늘 장중 값은 쓰지 않는다
    tm = tm[~tm["theme"].isin([F.NO_THEME, ""])]
    mem = lambda m: {t: list(g["code"]) for t, g in tm[tm["market"] == m].groupby("theme")}
    tab = table(kr, mem("kr"), dict(zip(tm["code"], tm["name"])))
    base = kr["ret"].index[-1]
    if (pd.Timestamp(day) - base).days > 6:
        raise ValueError(f"한국 자료가 오래됨: {base.date()}")
    U = F.themes(us, mem("us"))
    o = sorted(U, key=lambda t: -U[t]["d1"])
    show = lambda ts: [{"theme": t} | tab[t] for t in ts]
    return {"date": day, "written": now.strftime("%H:%M"), "pilot": now.hour >= 9, "base": {"kr": str(base.date()), "us": str(us["ret"].index[-1].date())},
            "picks": show(pick(tab)), "hot": [r | {"state": state(r)} for r in show(hot(tab))],
            "us": [{"theme": t, "d1": round(float(U[t]["d1"]), 1), "kr": F.LINKS.get(t, [])} for t in o[:3] + o[-3:]]}


def scores(recs: list[dict], ret: pd.DataFrame) -> list[dict]:
    """기록을 다시 읽어 매번 새로 계산한다. kind: 새 테마(picks) / 비교 대상(hot)."""
    out, seen = [], {}
    for r in sorted((r for r in recs if not r["pilot"]), key=lambda r: r["date"]):
        i = int(ret.index.searchsorted(pd.Timestamp(r["date"])))
        for kind in ("picks", "hot"):
            for x in r[kind]:
                k = (kind, x["theme"])
                if k in seen and i - seen[k] < GAP:
                    continue
                seen[k] = i
                m = [c for c in x["codes"] if c in ret]
                f = lambda n: None if i + n >= len(ret) or not m else (lambda c: round(float((c[m].mean() - c.mean()) * 100), 1))((1 + ret.iloc[i + 1:i + n + 1].fillna(0)).prod() - 1)
                out.append({"date": r["date"], "kind": kind, "theme": x["theme"], "d5": f(5), "d20": f(20)})
    return out


def tally(sc: list[dict], kind: str, k: str) -> dict:
    v = [s[k] for s in sc if s["kind"] == kind and s[k] is not None]
    return {"n": len(v), "win": sum(x > 0 for x in v), "avg": round(sum(v) / len(v), 1) if v else None}


def check(rec: dict, n: dict) -> None:
    bad = [k for k in ("headline", "us", "checks") if not n.get(k)]
    for x in rec["picks"]:
        g = n.get("picks", {}).get(x["theme"], {})
        bad += [f"{x['theme']}.{k}" for k in ("why", "weak") if not g.get(k)] + ([] if g.get("conf") in ("중간", "낮음") else [f"{x['theme']}.conf(중간|낮음)"])
    bad += [f"뜬 테마 {x['theme']}" for x in rec["hot"] if not n.get("hot", {}).get(x["theme"])]
    bad += [f"출처 주소 {s.get('url')}" for s in n.get("sources", []) if not str(s.get("url", "")).startswith("https://")]
    extra = set(n.get("picks", {})) - {x["theme"] for x in rec["picks"]}
    if bad or extra:
        raise ValueError(f"글 파일에 빠졌거나 틀린 것: {bad}, 기록에 없는 테마: {sorted(extra)}")


# ---------- 페이지 ----------
e = lambda x: escape(str(x), quote=True)
sg = lambda v, d=1: f"{v:+,.{d}f}".replace("-", "−")
cls = lambda v: "up" if v > 0 else "dn" if v < 0 else ""
won = lambda v: f"{v:+,.0f}억".replace("-", "−")
md = lambda d: f"{int(d[5:7])}월 {int(d[8:10])}일"


def bar(v: float, top: float) -> str:
    w = min(abs(v) / top * 50, 50) if top else 0
    return f'<i class="bar"><b class="{cls(v)}" style="width:{w:.1f}%;{"left" if v >= 0 else "right"}:50%"></b></i>'


def move(picks: list[dict]) -> str:
    """점 두 개와 화살표: 석 달 위치(빈 점)에서 최근 5일(찬 점)로."""
    lim = max([abs(v) for r in picks for v in (r["r60"], r["r5"])] + [5]) * 1.12
    x = lambda v: 50 + v / lim * 50
    row = lambda r: (f'<li><h3>{e(r["theme"])}</h3><div class="track"><u style="left:{min(x(r["r60"]), x(r["r5"])):.1f}%;width:{abs(x(r["r5"]) - x(r["r60"])):.1f}%"></u>'
                     f'<s style="left:{x(r["r60"]):.1f}%"></s><b style="left:{x(r["r5"]):.1f}%"></b></div>'
                     f'<p><span>석 달 {sg(r["r60"])}</span><strong>최근 5일 {sg(r["r5"])}</strong></p></li>')
    return f'<ul class="move">{"".join(map(row, picks))}</ul><p class="axis"><span>◀ 평균보다 약함</span><span>평균보다 강함 ▶</span></p>'


def flags(r: dict) -> str:
    f = [f'{r["big"]} 한 종목이 거래의 {r["solo"]:.0f}%'] if r["solo"] >= F.SOLO else []
    f += ["거래는 아직 평소 수준"] if r["x5"] < 1.2 else []
    f += [f'직전 거래일에 평균보다 {abs(r["d1"]):.1f}%p 약함'] if r["d1"] <= -1 else []
    return "".join(f"<li>{e(x)}</li>" for x in f)


def card(r: dict, n: dict) -> str:
    st = "".join(f'<tr><th>{e(s["name"])}</th><td class="{cls(s["r5"])}">{sg(s["r5"])}%</td><td class="{cls(s["won5"])}">{won(s["won5"])}</td></tr>' for s in r["stocks"])
    fl = flags(r)
    return (f'<article><header><h3>{e(r["theme"])}</h3><span class="conf">확신 {e(n["conf"])}</span></header>'
            f'<p class="won {cls(r["won5"])}">{won(r["won5"])}<small>5일간 외국인·기관 순매수, 거래대금의 {sg(r["net5"])}%</small></p>'
            f'<p><strong>왜</strong> {e(n["why"])}</p><p><strong>약점</strong> {e(n["weak"])}</p>' + (f'<ul class="flag">{fl}</ul>' if fl else "") +
            f'<table><thead><tr><th>많이 산 종목</th><td>5일 수익률</td><td>5일 순매수</td></tr></thead><tbody>{st}</tbody></table></article>')


def lead(week: dict | None, day: str) -> str:
    if not week or week["date"] != day:
        return ""
    us = {p[2]: p[3] for p in PAIRS}
    side = lambda g: "".join(f'<li><span>{e(us[r["us"]])} → {e(NAME[r["kr"]])}</span><em class="{cls(r["rel"])}">{sg(r["rel"])}</em></li>' for r in week["rows"] if r["group"] == g)
    return (f'<section><h2>미국 업종 선행표</h2><p class="note">미국 업종이 S&amp;P500보다 60일간 얼마나 앞섰는지(%p). 약 석 달을 보는 참고표</p>'
            f'<div class="two"><div><h3>강한 6개</h3><ul class="rows">{side("top")}</ul></div><div><h3>약한 6개</h3><ul class="rows">{side("bottom")}</ul></div></div></section>')


def score_html(sc: list[dict]) -> str:
    def line(name, kind):
        a, b = tally(sc, kind, "d5"), tally(sc, kind, "d20")
        f = lambda t: "아직 없음" if not t["n"] else f'{t["n"]}건 중 {t["win"]}건, 평균 {sg(t["avg"])}%p'
        return f"<tr><th>{name}</th><td>{f(a)}</td><td>{f(b)}</td></tr>"
    few = tally(sc, "picks", "d20")["n"] < ENOUGH
    return ('<table><thead><tr><th>평균을 이긴 횟수</th><td>5일 뒤</td><td>20일 뒤</td></tr></thead><tbody>' + line("새로 움직인 테마", "picks") + line("이미 뜬 테마", "hot") +
            f'</tbody></table>' + (f'<p class="note">20일 결과가 {ENOUGH}건 모이기 전에는 이 방법이 맞는지 판단하지 않는다.</p>' if few else ""))


def page(rec: dict, n: dict, sc: list[dict], past: list[tuple[dict, dict]] = (), week: dict | None = None, sample: bool = False) -> str:
    check(rec, n)
    P, H = rec["picks"], rec["hot"]
    wd = "월화수목금토일"[datetime.fromisoformat(rec["date"]).weekday()]
    top_us, top_h = max(abs(r["d1"]) for r in rec["us"]), max([abs(r["won5"]) for r in H] + [1])
    mk = "".join(f'<li>{e(m["name"])}<strong>{e(m["value"])}</strong><em class="{"up" if str(m["chg"]).startswith("+") else "dn" if str(m["chg"])[:1] in "-−" else ""}">{e(m["chg"])}</em></li>' for m in n.get("market", [])[:4])
    us = "".join(f'<li><span>{e(r["theme"])}</span>{bar(r["d1"], top_us)}<em class="{cls(r["d1"])}">{sg(r["d1"])}</em></li>' for r in rec["us"])
    hs = "".join(f'<li><div><h3>{e(r["theme"])}</h3><span class="st" data-s="{e(r["state"])}">{e(r["state"])}</span></div><em class="{cls(r["won5"])}">{won(r["won5"])}</em><i class="full"><b class="{cls(r["won5"])}" style="width:{abs(r["won5"]) / top_h * 100:.1f}%"></b></i><p>{e(n["hot"][r["theme"]])}</p></li>' for r in H)
    ck = "".join(f'<article><h3>{e(c["what"])}</h3><p class="ok"><strong>○ 맞음</strong>{e(c["right"])}</p><p class="no"><strong>✕ 틀림</strong>{e(c["wrong"])}</p></article>' for c in n["checks"])
    dt = "".join(f'<li><strong>{e(d["day"])}</strong><span>{e(d["what"])}</span></li>' for d in n.get("dates", []))
    src = "".join(f'<li><a href="{e(s["url"])}">{e(s["title"])}</a></li>' for s in n.get("sources", []))
    ps = "".join(f'<li><strong>{md(r["date"])}</strong><span>{e(m["headline"])}<small>{e(", ".join(x["theme"] for x in r["picks"]) or "새 테마 없음")}</small></span></li>' for r, m in past)
    hero = move(P) if P else '<p class="none">조건을 채운 새 테마가 없다.</p>'
    body = f"""<div class="hero"><p class="date">{md(rec["date"])} {wd}요일 아침{" · 보기용 시안" if sample else ""}</p><h1>{e(n["headline"])}</h1><p class="sub">{e(n.get("sub", ""))}</p>
<h2>새로 움직이는 테마</h2>{hero}<p class="note">전체 종목 평균과의 차이(%p). 빈 점은 석 달(60거래일), 찬 점은 최근 5거래일. 한국 {md(rec["base"]["kr"])} 종가</p></div>
<main><section><h2>간밤 미국, 전날 한국</h2><ul class="mk">{mk}</ul><p>{e(n["us"]["line"])}</p><ul class="rows">{us}</ul><p class="note">하루 등락, 미국 전체 종목 평균과의 차이(%p). {md(rec["base"]["us"])} 종가</p><p><strong>한국에는</strong> {e(n["us"].get("to", ""))}</p></section>
{f'<section><h2>새 테마 자세히</h2><div class="cards">{"".join(card(r, n["picks"][r["theme"]]) for r in P)}</div></section>' if P else ""}
<section><h2>이미 뜬 테마, 계속 가나</h2><ul class="rows hot">{hs}</ul><p class="note">막대는 최근 5거래일 외국인·기관 순매수. 빨강은 샀고 파랑은 팔았다.</p></section>
<section><h2>오늘 확인할 것</h2><div class="cards">{ck}</div></section>
{f'<section><h2>일정</h2><ul class="list">{dt}</ul></section>' if dt else ""}{lead(week, rec["date"])}
<section><h2>지금까지 성적</h2>{score_html(sc)}</section>
{f'<section><h2>지난 시황</h2><ul class="list">{ps}</ul></section>' if ps else ""}
<footer><p>매수 추천이 아니라 관찰용이다. 새 테마를 고르는 기준은 아직 수익으로 검증되지 않았다.</p>{f'<details><summary>출처 {len(n["sources"])}개</summary><ul>{src}</ul></details>' if src else ""}</footer></main>"""
    return (Path(__file__).parent / "board.html").read_text(encoding="utf-8").replace("<!--BODY-->", body)


def summary(rec: dict, sc: list[dict]) -> str:
    L = [f"기준: 한국 {rec['base']['kr']}, 미국 {rec['base']['us']}" + (" / 9시를 넘겨 성적에서 뺌" if rec["pilot"] else ""), "[새로 움직이는 테마]" + ("" if rec["picks"] else " 없음")]
    f = lambda r: (f"- {r['theme']}: 60일 {r['r60']:+}, 20일 {r['r20']:+}(5일 전 {r['prev20']:+}), 5일 {r['r5']:+}, 마지막 날 {r['d1']:+}, 거래 비중 {r['x5']}배, 5일 순매수 {r['won5']:+,.0f}억({r['net5']:+}%), 최대 종목 {r['big']} {r['solo']:.0f}% / "
                   + ", ".join(f"{s['name']} 5일 {s['r5']:+}% 순매수 {s['won5']:+,.0f}억 마지막 날 {s['d1']:+}%" for s in r["stocks"]))
    L += map(f, rec["picks"])
    L += ["[이미 뜬 테마]"] + [f(r) + f" → {r['state']}" for r in rec["hot"]] + ["[간밤 미국]"] + [f"- {r['theme']} {r['d1']:+} → {', '.join(r['kr']) or '이어지는 테마 없음'}" for r in rec["us"]]
    for k, t in (("picks", "새 테마"), ("hot", "이미 뜬 테마")):
        L.append(f"성적 {t}: 5일 {tally(sc, k, 'd5')}, 20일 {tally(sc, k, 'd20')}")
    return "\n".join(L)


def main(argv: list[str], root: Path = DIR, now: datetime | None = None) -> None:
    now = now or datetime.now(KST)
    days: dict = {}
    for p in sorted((F.ROOT / "research" / "nhplug" / "flow_history").glob("*.json")):
        days.update(json.loads(p.read_text(encoding="utf-8")))
    kr, p = F.kr_panel(days), root / f"{now.date()}.json"
    try:
        if not p.exists():                                                         # 한 번 쓴 기록은 다시 쓰지 않는다
            write(p, record(kr, F.panel(F.load_days("us"), "us"), load_map_all(), now))
        rec = read(p, None)
        old = [read(q, None) for q in sorted(root.glob("*.json"))]
        sc = scores(old, kr["ret"][kr["ret"].index < pd.Timestamp(now.date())])
        if argv[:1] == ["--page"]:
            note = lambda d: read(root / "notes" / f"{d}.json", None)
            if note(rec["date"]) is None:
                raise ValueError(f"글 파일이 없음: {root / 'notes' / (rec['date'] + '.json')}")
            past = [(r, note(r["date"])) for r in old[::-1] if r["date"] < rec["date"] and note(r["date"])][:5]
            Path(argv[1]).write_text(page(rec, note(rec["date"]), sc, past, read(OUT / "us_lead" / "weeks" / f"{rec['date']}.json", None), "--sample" in argv), encoding="utf-8")
            print("페이지 저장:", argv[1])
        else:
            print(summary(rec, sc))
    except ValueError as x:
        sys.exit(f"만들지 못함: {x}")


if __name__ == "__main__":
    main(sys.argv[1:])
