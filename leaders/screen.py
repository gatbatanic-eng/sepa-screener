"""현재 주도 섹터·산업·종목을 뽑아 CSV와 HTML로 저장한다.  python -m leaders.screen
먼저 `python -m leaders.collect now` 로 최근 시세를 받는다. 등급은 results/persistence.csv 를 쓴다."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from . import engine as E
from .collect import DATA, HERE
from .names import ko
from . import track

OUT = HERE / "results"
PAGE = HERE.parent / "docs" / "leaders" / "index.html"      # 공개 페이지(메뉴는 docs/nav.js)
TZ = {"us": "America/New_York", "kr": "Asia/Seoul"}


def drop_open_day(px, m, now=None):
    """장이 끝나지 않은 당일 일봉은 뺀다."""
    t = now or pd.Timestamp.now(tz=TZ[m])
    end = t.normalize().tz_localize(None) - (pd.Timedelta(0) if t.hour >= 17 else pd.Timedelta(days=1))
    return {k: v[v.index <= end] for k, v in px.items()}


def build(m):
    uni = pd.read_csv(DATA / f"uni_{m}.csv"); px = drop_open_day(pd.read_pickle(DATA / f"px_{m}_now.pkl"), m)
    px = {k: v[[s for s in uni.symbol if s in v]] for k, v in px.items()}
    A, r, ok, u, bad = E.prepare(px, uni, m)
    d = A.index[-1]; G = {}
    for lev, col in (("섹터", "sector"), ("산업", "industry")):
        mem = E.members(list(A), u[col].to_numpy()); g = E.group_index(r, mem, ok); s = E.group_score(g)
        t = pd.DataFrame({k: (g / g.shift(n) - 1).loc[d] for k, n in E.LB.items()}); t["지속"] = s.loc[d]
        t["종목수"] = [len(mem[x]) for x in t.index]
        G[lev] = t; score = s
    stop = E.frozen(A); print(m, "시세 멈춤으로 제외:", ", ".join(u["name"][stop.index[stop & ok.loc[d]]]) or "없음")
    now = ok.loc[d] & ~stop; S = pd.DataFrame({k: (A / A.shift(n) - 1).loc[d] for k, n in E.LB.items()})
    S["지속"] = E.stock_score(A, score, u["industry"].to_dict(), ok).loc[d]
    S["고점대비"] = (A / A.rolling(252, min_periods=240).max()).loc[d] - 1
    S["거래대금"] = px["val"].reindex(A.index)[list(A)].rolling(20, min_periods=15).mean().loc[d]     # 20일 평균(원·달러)
    S = S[now]
    if "size" in u:
        S["규모"] = u["size"]
    S["주도기간수"] = sum((S[k].rank(pct=True) > .8).astype(int) for k in E.LB)
    S.insert(0, "이름", u["name"]); S.insert(1, "섹터", u["sector"]); S.insert(2, "산업", u["industry"])
    return d, G, S, bad


def num(x, n=4):
    return None if x is None or pd.isna(x) else round(float(x), n)


def summary(nm, d, G, S, T):
    f = lambda x, p, n, name: ", ".join(f"{name(i)} {v:+.1%}" for i, v in x[p].nlargest(n).items())
    o = [f"## {nm} ({d.date()} 종가)", "", "| 기간 | 섹터 | 산업 | 종목 |", "|---|---|---|---|"]
    o += [f"| {p} | {f(G['섹터'], p, 2, str)} | {f(G['산업'], p, 3, ko)} | {f(S, p, 5, lambda i: S['이름'][i])} |" for p in E.LB]
    top = S.sort_values(["주도기간수", "지속"], ascending=False).head(10)
    o += ["", "여러 기간을 함께 이끄는 종목: " + ", ".join(f"{a}({b}/5)" for a, b in zip(top["이름"], top["주도기간수"])), ""]
    o += [f"실전 기록: {T['일수']}일 저장({T['시작']}부터)", ""]
    return "\n".join(o)


def home(D):
    """홈(docs/index.html)이 읽는 작은 요약. 섹터는 최근 1개월 수익률순, 종목은 주도 기간 수 → 추세 점수순.
    주도 기간이 4개 이상인 종목은 모두, 나머지는 섹터마다 상위 10개까지만 싣는다."""
    out = {"generatedAt": D["만든날"], "markets": {}}
    for nm, M in D["시장"].items():
        rows, seen = [], {}
        for r in sorted(M["종목"], key=lambda r: (-r[11], -(r[9] if r[9] is not None else -1))):
            seen[r[2]] = seen.get(r[2], 0) + 1
            if r[11] >= 4 or seen[r[2]] <= 10:
                rows.append({"code": r[0], "name": r[1], "sector": r[2], "industry": r[3], "month": r[6], "score": r[9], "high": r[10], "periods": r[11]})
        sec = sorted(([r[0], r[3], r[7]] for r in M["섹터"] if r[3] is not None), key=lambda x: -x[1])
        out["markets"][{"미국": "us", "한국": "kr"}[nm]] = {"date": M["기준일"], "sectors": sec, "stocks": rows}
    return out


def main():
    R = pd.read_csv(OUT / "persistence.csv"); D = {"만든날": str(pd.Timestamp.now(tz="Asia/Seoul").date()), "기간": list(E.LB), "시장": {}}; md = []
    for m, nm in (("us", "미국"), ("kr", "한국")):
        d, G, S, bad = build(m)
        print(nm, d.date(), "종목", len(S), "섹터", len(G["섹터"]), "산업", len(G["산업"]), "제외한 오류 수익률", bad)
        if (pd.Timestamp.now() - d).days > 12:
            raise RuntimeError(f"{nm} 시세가 오래됨: {d.date()}")
        track.save(m, d, G, S); T = track.score(m, drop_open_day(pd.read_pickle(DATA / f"px_{m}_now.pkl"), m)["adj"])
        md.append(summary(nm, d, G, S, T))
        S.round(4).to_csv(OUT / f"latest_{m}.csv", encoding="utf-8-sig", index_label="코드")
        pick = R[(R["시장"] == nm) & ~((R["단위"] != "종목") & (R["시장"] == "미국") & R["자료"].str.contains("생존"))]
        ev = {}
        for x in pick.to_dict("records"):
            ev.setdefault(x["단위"], {}).setdefault(x["순위기준"], []).append([x["다음"], x["등급"], num(x["초과수익"], 5), num(x["적중률"], 3), num(x["t"], 1)])
        grp = {lev: [[ko(k), *[num(v[p]) for p in E.LB], num(v["지속"], 3), int(v["종목수"])] for k, v in t.iterrows()] for lev, t in G.items()}
        st = [[c.split(".")[0] if m == "kr" else c, v["이름"], v["섹터"] if isinstance(v["섹터"], str) else "미분류", ko(v["산업"]) if isinstance(v["산업"], str) else "미분류",
               *[num(v[p]) for p in E.LB], num(v["지속"], 3), num(v["고점대비"], 3), int(v["주도기간수"]), int(v["거래대금"]), *([v["규모"]] if m == "us" else [])] for c, v in S.iterrows()]
        D["시장"][nm] = {"기준일": str(d.date()), "근거": ev, **grp, "종목": st, "기록": T}
    h = (HERE / "page.html").read_text(encoding="utf-8").replace("/*DATA*/null", json.dumps(D, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    (OUT / "latest.md").write_text("# 주도주 지도\n\n규칙에 따른 계산이며 투자 권유가 아닙니다. 검증 등급과 한계는 [README](../README.md)를 보세요.\n\n" + "\n".join(md), encoding="utf-8")
    PAGE.parent.mkdir(parents=True, exist_ok=True)
    PAGE.write_text(h, encoding="utf-8")
    (PAGE.parent / "home.json").write_text(json.dumps(home(D), ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
