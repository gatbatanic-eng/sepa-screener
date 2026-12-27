"""산업 따라가기 실전 기록 (규칙: PREREG.md).  python -m industry_follow.run"""
from __future__ import annotations

import io
import json
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 AppleWebKit/537.36"}
NY = "America/New_York"
FIRST = pd.Period("2026-12", "M")            # 첫 기록의 기준 달
FRENCH_FIRST = "2027-01"
TOP, COST, MARKET = 5, .001, "VTI"
ETF = {"SMH": "반도체", "IGV": "소프트웨어", "FDN": "인터넷", "PPH": "제약", "XBI": "바이오", "IHI": "의료기기", "IHF": "의료서비스", "ITA": "항공우주·방산",
       "IYT": "운송", "JETS": "항공사", "ITB": "주택건설", "XRT": "소매", "KBE": "은행", "KIE": "보험", "IAI": "증권", "IYR": "부동산", "XOP": "석유·가스 개발",
       "OIH": "석유 서비스", "XME": "금속·광산", "GDX": "금광", "COPX": "구리 광산", "MOO": "농업", "XLP": "필수소비재", "XLU": "유틸리티", "PEJ": "여가",
       "IYZ": "통신", "PAVE": "인프라 건설", "PHO": "물", "WOOD": "목재·종이", "XLB": "화학·소재"}


def chart(sym, p1, p2):
    """배당 포함 일별 종가. 상장폐지 등으로 없으면 None."""
    for k in range(5):
        r = requests.get(f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d&includeAdjustedClose=true", headers=UA, timeout=60)
        if r.status_code == 200:
            break
        if r.status_code in (400, 404):
            return None
        time.sleep(3 * (k + 1))
    else:
        raise RuntimeError(f"{sym} HTTP {r.status_code}")
    j = r.json()["chart"]["result"]
    if not j or "timestamp" not in j[0]:
        return None
    d = pd.to_datetime(j[0]["timestamp"], unit="s", utc=True).tz_convert(NY).tz_localize(None).normalize()
    s = pd.Series(j[0]["indicators"]["adjclose"][0]["adjclose"], index=d, dtype=float).dropna()
    return s[~s.index.duplicated(keep="last")]


def closed(P, now):
    """이미 마감한 거래일만 남긴다(장중 값 제외). 마감은 뉴욕 16시, 여유 30분."""
    return P[(P.index.tz_localize(NY) + pd.Timedelta(hours=16, minutes=30)) <= now]


def signal_month(now):
    """기록할 달. UTC 1~6일이면 지난달, 아니면 None."""
    d = now.tz_convert("UTC")
    m = pd.Period(year=d.year, month=d.month, freq="M") - 1
    return m if d.day <= 6 and m >= FIRST else None


def month_end(P, m):
    """그 달의 마지막 거래일. 마지막 평일 값이 없으면 None(휴장이거나 아직 안 들어옴)."""
    x = P.index[P[MARKET].notna() & (P.index.to_period("M") == m)]
    last = pd.bdate_range(m.start_time, m.end_time)[-1].normalize()
    return (x[-1], x[-1] == last) if len(x) else (None, False)


def rank(P, day):
    """day 종가까지 12개월 수익률. 시작가는 12개월 전 달의 마지막 거래일 종가."""
    m0 = (day.to_period("M") - 12).end_time; Q = P[[c for c in ETF if c in P]]
    a, b = Q[Q.index <= m0].iloc[-5:], Q[Q.index <= day].iloc[-5:]            # 최근 5거래일 안에 값이 있어야 한다
    if not len(a) or a.index[-1] < m0.normalize() - pd.Timedelta(days=6):
        raise RuntimeError("12개월 전 가격이 없음")
    return (b.ffill().iloc[-1] / a.ffill().iloc[-1] - 1).dropna().sort_values(ascending=False)


def records():
    return [json.loads(f.read_text(encoding="utf-8")) for f in sorted((HERE / "history").glob("????-??.json"))]


def save(P, now):
    """지난달 말 기준 기록을 한 번만 저장한다. 저장하지 않았으면 이유를 돌려준다."""
    m = signal_month(now)
    if m is None:
        return "저장 기간 아님(매달 1~6일, 2026년 12월분부터)"
    f = HERE / "history" / f"{m}.json"
    if f.exists():
        return "이미 저장됨"
    day, full = month_end(P, m)
    if day is None or (not full and now.tz_convert("UTC").day < 3):
        return "월말 종가가 아직 없음"
    r = rank(P, day)
    if len(r) < 24:                           # 후보 30개의 80%
        raise RuntimeError(f"가격을 받은 후보가 {len(r)}개뿐이라 저장하지 않음")
    f.parent.mkdir(exist_ok=True)
    f.write_text(json.dumps({"month": str(m), "signal_date": str(day.date()), "saved_at": now.tz_convert("UTC").isoformat(timespec="seconds"), "picks": list(r.index[:TOP]),
                             "ret12": {k: round(float(v), 4) for k, v in r.items()}}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return "저장함"


def frozen():
    """이미 끝난 달의 성적. 다시 계산하지 않는다."""
    f = HERE / "results" / "etf.csv"
    if not f.exists():
        return {}
    d = pd.read_csv(f, keep_default_na=False); return {x["month"]: {**x, "picks": x["picks"].split()} for x in d[~d["open"]].to_dict("records")}


def score(P, recs, fixed=None):
    """저장 뒤 첫 마감 종가에 갈아타고 다음 기록까지 보유. 끝나지 않은 구간은 open=True. 시세가 사라진 종목은 빼고 missing 에 적는다."""
    F = P.ffill(); cut = F.index.tz_localize(NY) + pd.Timedelta(hours=13)     # 조기 폐장일도 안전하게 13시 전 저장분만 그날 종가로 체결
    ent = [(x, F.index[cut > pd.Timestamp(x["saved_at"])]) for x in recs]; ent = [(x, d[0]) for x, d in ent if len(d)]
    rows, w = [], pd.Series(dtype=float)
    for i, (x, a) in enumerate(ent):
        done = i + 1 < len(ent); b = ent[i + 1][1] if done else F.index[-1]
        new = pd.Series(1 / len(x["picks"]), index=x["picks"]); turn = float(new.sub(w, fill_value=0).abs().sum())
        have = [c for c in x["picks"] if c in F and pd.notna(F.loc[a, c])]
        if not have:
            raise RuntimeError(f"{x['month']} 보유 종목 시세가 모두 없음")
        g = F.loc[b, have] / F.loc[a, have]; al = [c for c in ETF if c in F and pd.notna(F.loc[a, c])]
        r = (1 - COST * turn) * float(g.mean()) - 1; w = new[have] * g; w = w / w.sum()
        rows.append((fixed or {}).get(x["month"]) or dict(month=x["month"], entry=str(a.date()), exit=str(b.date()), open=not done, picks=x["picks"], missing=" ".join(c for c in x["picks"] if c not in have), traded=round(turn, 3), ret=r,
                         market=float(F.loc[b, MARKET] / F.loc[a, MARKET] - 1), all30=float((F.loc[b, al] / F.loc[a, al]).mean() - 1)))
    return rows


def french_table(name):
    """프렌치 월간 첫 표(시가총액 가중)."""
    r = requests.get(f"https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/{name}_CSV.zip", headers=UA, timeout=90); r.raise_for_status()
    z = zipfile.ZipFile(io.BytesIO(r.content)); L = z.read(z.namelist()[0]).decode("latin1").splitlines()
    i = next(k for k, x in enumerate(L) if re.match(r"\s*\d{6}\s*,", x)); head = [c.strip() for c in L[i - 1].split(",")][1:]; rows = []
    for x in L[i:]:
        if not re.match(r"\s*\d{6}\s*,", x):
            break
        rows.append([c.strip() for c in x.split(",")])
    d = pd.DataFrame(rows).set_index(0).astype(float); d.columns = head[:d.shape[1]]
    d.index = pd.PeriodIndex([f"{k[:4]}-{k[4:]}" for k in d.index], freq="M")
    return d.where(d > -99) / 100


def french_rows(I, F, have=(), first=FRENCH_FIRST):
    """원래 규칙의 월별 결과. first 이전 달은 계산하지 않는다."""
    out = []
    for t in I.index[I.index >= pd.Period(first, "M")]:
        if str(t) in have or t not in F.index:
            continue
        past = I[(I.index < t) & (I.index >= t - 12)]
        if len(past) < 12:
            continue
        s = (1 + past.loc[:, past.notna().all() & I.loc[t].notna()]).prod(); top = list(s.sort_values(ascending=False).index[:TOP])
        out.append(dict(month=str(t), picks=" ".join(top), ret=float(I.loc[t, top].mean()) - .02 / 12, market=float(F.loc[t, "Mkt-RF"] + F.loc[t, "RF"])))
    return out


def french(now):
    """새로 나온 달만 덧붙인다. 이미 적은 달은 고치지 않는다."""
    f = HERE / "results" / "french.csv"; old = pd.read_csv(f) if f.exists() else pd.DataFrame(columns=["month", "picks", "ret", "market"])
    if now.tz_convert("UTC") < pd.Timestamp("2027-02-01", tz="UTC"):
        return old
    new = french_rows(french_table("49_Industry_Portfolios"), french_table("F-F_Research_Data_Factors"), set(old["month"]))
    if new:
        n = pd.DataFrame(new).assign(first_seen=str(now.date())); old = pd.concat([old, n]) if len(old) else n; old.to_csv(f, index=False, float_format="%.6f")
    return old


def summary(ret, mkt):
    a, b = (float(np.prod(1 + np.asarray(x, float)) - 1) for x in (ret, mkt)); return dict(n=len(ret), ret=a, market=b, win=float(np.mean(np.asarray(ret) > np.asarray(mkt))) if len(ret) else None)


def report(recs, rows, fr, note, P):
    p = lambda v: f"{v * 100:+.1f}%"; nm = lambda k: f"{ETF.get(k, k)}({k})"
    L = ["# 산업 따라가기 실전 기록", "", "규칙에 따른 계산이며 투자 권유가 아니다. 과거 검증에서 합격하지 못한 규칙을 지켜보는 기록이다. 규칙은 [PREREG](../PREREG.md).", ""]
    if recs:
        x = recs[-1]; L += [f"## 이번 달 상위 5개 산업 ({x['signal_date']} 종가 기준)", "", "| 산업(ETF) | 12개월 수익률 |", "|---|---|", *[f"| {nm(k)} | {p(x['ret12'][k])} |" for k in x["picks"]], ""]
    else:
        d = P.index[-1]; r = rank(P, d); L += [f"## 미리보기 ({d.date()} 종가, 저장·채점하지 않음)", "", "| 산업(ETF) | 약 12개월 수익률 |", "|---|---|", *[f"| {nm(k)} | {p(v)} |" for k, v in r.iloc[:TOP].items()], "", "첫 정식 기록은 2026년 12월 말 종가로 2027년 1월 초에 저장한다.", ""]
    for t, q in (("ETF 기록(비용 포함)", [r for r in rows if not r["open"]]), ("원래 규칙(프렌치 자료, 1~2개월 늦음)", fr.to_dict("records"))):
        L += [f"## {t}", ""]
        if not q:
            L += ["아직 끝난 달이 없다.", ""]; continue
        s = summary([r["ret"] for r in q], [r["market"] for r in q]); L += [f"{s['n']}개월 누적 {p(s['ret'])}, 시장 {p(s['market'])}, 시장을 이긴 달 {s['win']:.0%}." + (" 12개월이 되기 전에는 판단하지 않는다." if s["n"] < 12 else ""), "",
              "| 기준 달 | 전략 | 시장 | 보유 |", "|---|---|---|---|", *[f"| {r['month']} | {p(r['ret'])} | {p(r['market'])} | {', '.join(ETF[k] for k in r['picks']) if isinstance(r['picks'], list) else r['picks']} |" for r in q[-12:]], ""]
    o = [r for r in rows if r["open"] and r["exit"] > r["entry"]]
    if o:
        L += [f"진행 중({o[0]['entry']}부터 {o[0]['exit']}까지): 전략 {p(o[0]['ret'])}, 시장 {p(o[0]['market'])}", ""]
    return "\n".join([*L, f"상태: {note}", ""])


def main(now=None):
    now = now or pd.Timestamp.now(tz="UTC"); recs = records(); first = pd.Timestamp(recs[0]["signal_date"], tz="UTC") if recs else now
    p1, p2 = int((min(first, now) - pd.Timedelta(days=430)).timestamp()), int(now.timestamp()); syms = [*ETF, MARKET]
    with ThreadPoolExecutor(6) as ex:
        got = dict(zip(syms, ex.map(lambda s: chart(s, p1, p2), syms)))
    miss = [s for s, v in got.items() if v is None]
    if MARKET in miss:
        raise RuntimeError("VTI 가격을 받지 못함")
    P = closed(pd.DataFrame({s: v for s, v in got.items() if v is not None}).sort_index(), now)
    note = save(P, now); recs = records(); rows = score(P, recs, frozen())
    try:
        fr = french(now)
    except Exception as e:                    # 프렌치 자료 장애가 ETF 기록을 막지 않게 한다. 다음 실행 때 다시 받는다
        f = HERE / "results" / "french.csv"; fr = pd.read_csv(f) if f.exists() else pd.DataFrame(); note += f" / 프렌치 자료를 받지 못함: {str(e)[:80]}"; print("::warning::", note)
    if any(r["missing"] for r in rows):
        note += " / 시세가 사라져 성적에서 뺀 종목: " + ", ".join(sorted({c for r in rows for c in r["missing"].split()}))
    if miss:
        note += " / 가격 없는 ETF: " + ", ".join(miss)
    txt = report(recs, rows, fr, note, P); (HERE / "results").mkdir(exist_ok=True); (HERE / "results" / "latest.md").write_text(txt, encoding="utf-8")
    if rows:
        pd.DataFrame(rows).assign(picks=[" ".join(r["picks"]) for r in rows]).to_csv(HERE / "results" / "etf.csv", index=False, float_format="%.6f")
    print(txt)


if __name__ == "__main__":
    main()
