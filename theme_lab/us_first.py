"""아침 시황의 앞부분: 미국 섹터 → 한국으로 이어지는 길 → 한국 주도 테마의 돈 흐름. (python -m theme_lab.us_first)
저장소 자료만 쓴다: 미국은 세파 스냅샷, 한국은 투자자별 순매수 기록(research/nhplug/flow_history), 환경은 docs/macro.json.
설명용이다. 기준값은 2026-12-25에 눈으로 정했고 수익을 예측한다고 검증되지 않았다. 매수 신호로 쓰지 않는다.
  상승: 60거래일(테마 종목의 단순 평균 - 전체 종목 평균). 거래 비중: 최근 20일 비중 / 그 앞 60일 비중(미국은 자료가 짧으면 있는 만큼).
  연결: 미국 테마의 하루 움직임과 바로 다음 한국 거래일의 짝 테마 움직임의 상관(각각 전체 평균을 뺀 값)."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from .daily import load_days, panel
from .data import ROOT, load_map_all
from .stages import NO_THEME

LONG, SHORT, SIDE, SURGE, NET, SOLO = 60, 20, 5.0, 1.5, 2.0, 50
MEMORY = ["005930", "000660", "402340"]                       # 거래대금이 너무 커서 비중의 분모에서 뺀다
LINKS = {                                                     # 미국 테마: 이어지는 한국 테마
    "보안": ["보안·IT인프라"], "IT서비스": ["인터넷·대형 IT서비스"], "소프트웨어": ["AI·소프트웨어"], "빅테크": ["인터넷·대형 IT서비스"],
    "메모리·저장장치": ["메모리"], "반도체 장비·소재": ["반도체 장비", "반도체 소재·부품"], "AI·프로세서 반도체": ["메모리", "파운드리·패키징", "팹리스·설계"],
    "AI 서버·네트워크": ["PCB·기판"], "광통신": ["통신장비·광통신"], "전자부품·계측": ["MLCC·대형 전자부품", "스마트폰·기타 전자부품"],
    "전력기기·냉각": ["전력기기·전선"], "발전·원전·태양광": ["원전", "신재생·수소"], "자동차": ["완성차·자동차부품", "2차전지"], "기계·자동화": ["로봇"],
    "방산": ["방산"], "항공기·엔진": ["우주·위성", "방산"], "건설·농업기계": ["건설·농업기계"], "운송·물류": ["해운·물류"], "여행·카지노·항공": ["여행·카지노·항공"],
    "미디어·게임": ["게임", "엔터·미디어·광고"], "바이오텍": ["바이오 신약", "바이오 생산·시밀러"], "대형 제약": ["제약"], "진단·연구장비·위탁": ["진단·유전체·연구장비"],
    "의료기기": ["미용·의료기기"], "은행": ["은행"], "증권·자산운용": ["증권·벤처투자"], "보험": ["보험"], "결제": ["핀테크·결제"], "가상자산·핀테크": ["핀테크·결제"],
    "화장품·생활용품": ["화장품"], "음식료·담배": ["음식료"], "유통": ["유통·의류·생활"], "통신": ["통신·유틸리티"], "전력·가스·수도": ["통신·유틸리티"],
    "석유·가스·정유": ["정유·화학"], "화학·포장": ["정유·화학"], "금속·리튬": ["철강·비철·상사", "2차전지"], "건자재·주택": ["건설·건자재"]}


def kr_panel(days: dict[str, dict]) -> dict:
    f = lambda i: pd.DataFrame({pd.Timestamp(d): {c: v[i] for c, v in r.items() if len(v) > i and v[i] is not None} for d, r in days.items()}).T.sort_index().astype(float)
    fr, ins, _, close, vol = (f(i) for i in range(5))
    keep = close.columns[close.notna().mean() > .9]
    fr, ins, close, vol = (x.reindex(columns=keep) for x in (fr, ins, close, vol))
    ret = close.ffill().pct_change(fill_method=None)
    return {"ret": ret.where(ret.abs() <= .31), "tv": close * vol / 1e8, "frgn": close * fr / 1e8, "inst": close * ins / 1e8}


def money(x: float | None, net: float | None, frgn: float = 0, inst: float = 0) -> str:
    """한국 테마의 돈 흐름 판정. x=거래 비중 배수, net=외국인+기관 순매수가 거래대금에서 차지하는 %."""
    if x is None or net is None:
        return "자료 부족"
    who = "" if frgn >= 0 and inst >= 0 else "(기관이 주도, 외국인 매도)" if frgn < 0 else "(외국인이 주도, 기관 매도)"
    if x >= SURGE:
        return f"큰손까지 유입{who}" if net >= NET else "거래만 쏠림, 큰손 비중 작음" if net >= 0 else "거래만 늘고 큰손은 매도"
    return f"큰손 매수, 거래 쏠림은 약함{who}" if net >= NET else "큰손 이탈" if net <= -NET else "뚜렷하지 않음"


def themes(p: dict, member: dict[str, list[str]], drop: list[str] = []) -> dict[str, dict]:
    ret, tv = p["ret"], p["tv"]
    if len(ret) <= LONG:
        raise ValueError(f"시세가 {len(ret)}거래일뿐")
    comp = lambda n: ((1 + ret.tail(n).fillna(0)).prod() - 1)[ret.tail(n).notna().mean() > .8] * 100
    c1, c60 = ret.iloc[-1].dropna() * 100, comp(LONG)
    whole = tv.drop(columns=[c for c in drop if c in tv]).sum(axis=1)
    out = {}
    for t, m in member.items():
        a, b = [c for c in m if c in c60.index], [c for c in m if c in c1.index]
        if len(a) < 3 or len(b) < 3:
            continue
        s = tv[a].sum(axis=1)
        share = s / whole
        prev = share.iloc[-SHORT - LONG:-SHORT].mean()
        top = tv[a].tail(SHORT).sum()
        r = {"n": len(a), "d1": c1[b].mean() - c1.mean(), "r60": c60[a].mean() - c60.mean(), "win": (c60[a] > c60.mean()).mean() * 100,
             "x": share.tail(SHORT).mean() / prev if prev > 0 else None, "from": prev * 100, "to": share.tail(SHORT).mean() * 100, "lead": top.idxmax(), "leadPct": top.max() / top.sum() * 100}
        if "frgn" in p:
            r["frgn"], r["inst"] = (float(p[k][a].tail(SHORT).sum().sum()) for k in ("frgn", "inst"))
            r["net"] = (r["frgn"] + r["inst"]) / s.tail(SHORT).sum() * 100
            r["money"] = money(r["x"], r["net"], r["frgn"], r["inst"]) + (", 한 종목 쏠림" if r["leadPct"] >= SOLO else "")
        out[t] = r
    return out


def link(us: pd.DataFrame, kr: pd.DataFrame, a: list[str], b: list[str]) -> tuple[float | None, int]:
    """미국 테마 a의 하루 움직임과 그 뒤 첫 한국 거래일의 한국 테마 b 움직임의 상관. (상관, 날 수)"""
    u = us[[c for c in a if c in us]].mean(axis=1) - us.mean(axis=1)
    k = kr[[c for c in b if c in kr]].mean(axis=1) - kr.mean(axis=1)
    pos = us.index.searchsorted(kr.index) - 1                  # 한국 날짜보다 앞선 마지막 미국 날짜
    df = pd.DataFrame({"u": [u.iloc[i] if i >= 0 else np.nan for i in pos], "i": pos, "k": k.to_numpy()}).dropna()
    df = df[df["i"] >= 0].drop_duplicates("i").tail(LONG)      # 미국이 쉰 뒤의 한국 거래일은 새 정보가 없다
    return (float(df["u"].corr(df["k"])), len(df)) if len(df) >= 30 else (None, len(df))


def relation(us: float, kr: float) -> str:
    if kr >= SIDE:
        return "미국과 함께 강함" if us >= SIDE else "한국만 강함"
    if us >= SIDE:
        return "미국만 강함"
    return "둘 다 약함" if us <= -SIDE and kr <= -SIDE else "미국보다 한국이 더 약함" if kr <= -SIDE else "미국 약세에도 버팀" if us <= -SIDE else "뚜렷하지 않음"


def build(us: dict, kr: dict, tm: pd.DataFrame) -> dict:
    tm = tm[~tm["theme"].isin(({NO_THEME} if isinstance(NO_THEME, str) else set(NO_THEME)) | {""})]
    mem = {m: {t: list(g["code"]) for t, g in tm[tm["market"] == m].groupby("theme")} for m in ("us", "kr")}
    for u, ks in LINKS.items():
        if u not in mem["us"] or any(k not in mem["kr"] for k in ks):
            raise ValueError(f"분류표에 없는 연결: {u} → {ks}")
    U, K = themes(us, mem["us"]), themes(kr, mem["kr"], MEMORY)
    pairs = []
    for u, ks in LINKS.items():
        for k in ks:
            if u in U and k in K:
                r, n = link(us["ret"], kr["ret"], mem["us"][u], mem["kr"][k])
                pairs.append({"us": u, "kr": k, "corr": r, "n": n, "relation": relation(U[u]["r60"], K[k]["r60"])})
    return {"usDate": str(us["ret"].index[-1].date()), "krDate": str(kr["ret"].index[-1].date()), "us": U, "kr": K, "pairs": pairs, "names": dict(zip(tm["code"], tm["name"]))}


def report(x: dict, macro: dict | None = None) -> str:
    U, K, P = x["us"], x["kr"], x["pairs"]
    strong = lambda c: "확인 불가" if c is None else "강함" if c >= .3 else "약함" if c >= .15 else "거의 없음"
    tail = lambda v: "늘어남" if v and v >= 1.2 else "줄어듦" if v and v <= .85 else "그대로"
    f = lambda v, d=1: "-" if v is None else f"{v:+.{d}f}"
    to = lambda u: ", ".join(f"{p['kr']} {f(K[p['kr']]['r60'])}({p['relation']}, 하루 연결 {strong(p['corr'])})" for p in P if p["us"] == u) or "이어지는 테마 없음"
    day = sorted(U, key=lambda t: -U[t]["d1"])
    L = [f"기준: 미국 {x['usDate']}, 한국 {x['krDate']} 종가. 숫자는 모두 전체 종목 평균과의 차이(%p)", "", "[1] 간밤 미국: 강한 4개, 약한 4개"]
    L += [f"- {t} {f(U[t]['d1'], 2)} → " + (", ".join(f"{p['kr']}(하루 연결 {strong(p['corr'])})" for p in P if p["us"] == t) or "이어지는 테마 없음") for t in day[:4] + day[-4:]]
    long = sorted(U, key=lambda t: -U[t]["r60"])
    L += ["", "[2] 미국 섹터 60일: 위 8개, 아래 6개", "| 미국 섹터 | 60일 | 평균보다 오른 종목 | 거래 비중 | 이어지는 한국 테마 60일 |", "| --- | --- | --- | --- | --- |"]
    L += [f"| {t} | {f(U[t]['r60'])} | {U[t]['win']:.0f}% | {U[t]['x']:.1f}배 {tail(U[t]['x'])} | {to(t)} |" for t in long[:8] + long[-6:]]
    lead = sorted(K, key=lambda t: -K[t]["r60"])[:8]
    early = [t for t in sorted(K, key=lambda t: -(K[t]["x"] or 0)) if t not in lead and (K[t]["x"] or 0) >= SURGE][:3]
    L += ["", "[3] 한국 주도 테마 8개와 거래가 몰린 그 밖의 테마", "| 한국 테마 | 60일 | 평균보다 오른 종목 | 거래 비중 | 외국인 20일(억) | 기관 20일(억) | 돈 흐름 | 이어지는 미국 섹터 60일 |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for t in lead + early:
        r = K[t]
        us = ", ".join(f"{p['us']} {f(U[p['us']]['r60'])}({p['relation']})" for p in P if p["kr"] == t) or "이어지는 섹터 없음"
        L.append(f"| {t} | {f(r['r60'])} | {r['win']:.0f}% | {r['from']:.1f}→{r['to']:.1f}% ({r['x']:.1f}배) | {r['frgn']:+,.0f} | {r['inst']:+,.0f} | {r['money']} | {us} |")
    m = (macro or {}).get("indicators", {})
    if m:
        L += ["", f"[4] 국내에 영향을 주는 환경 (docs/macro.json {macro.get('generated_at')}, 지표마다 날짜가 다름)"]
        for k in ("USDKRW", "DXY", "US10Y", "WTI", "VIX", "SOX", "KOSPI_FOREIGN"):
            if k in m and m[k].get("value") is not None:
                i, rate = m[k], m[k].get("kind") == "rate"
                unit = "bp" if rate else "%"
                L.append(f"- {i['name']} {i['value']:,.2f}{i['unit']} ({i['date']})" + ("" if i.get("chg_1w") is None else f", 1주 {i['chg_1w']:+.1f}{unit}, 1달 {i['chg_1m']:+.1f}{unit}"))
    return "\n".join(L)


def main() -> None:
    days: dict = {}
    for p in sorted((ROOT / "research" / "nhplug" / "flow_history").glob("*.json")):
        days.update(json.loads(p.read_text(encoding="utf-8")))
    mp = ROOT / "docs" / "macro.json"
    print(report(build(panel(load_days("us"), "us"), kr_panel(days), load_map_all()), json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else None))


if __name__ == "__main__":
    main()
