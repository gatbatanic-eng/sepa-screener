"""VIX 40 이상일 때 진입(탐색). 구간별 결과를 본 뒤 정한 기준이라 합격 판정은 하지 않는다. 사용: python vix40.py <prices.pkl 폴더> <vixcls.csv>
공포탐욕지수: python vix40.py <prices.pkl 폴더> <fear-greed.csv> fg 20  (지수가 20 이하인 날, 2011년부터)
신호일 t = 미국 t일 종가 VIX>=40 → 종목은 t+1 시가, 코스피는 t+1 종가 진입. 종목 비용 왕복 0.5%, 지수 비용 없음. 국면 = 60거래일 넘게 떨어지면 새 국면."""
import sys
from pathlib import Path
import numpy as np
import pandas as pd
from backtest import COST, signals, thin

HS = (20, 60, 120, 250)
x = pd.read_pickle(Path(sys.argv[1]) / "prices.pkl"); P = x["prices"]; cal = P["005930.KS"].index; N = len(cal)
fred = pd.read_csv(sys.argv[2], index_col=0, parse_dates=True).iloc[:, 0].dropna()
FG = len(sys.argv) > 3 and sys.argv[3] == "fg"; LV = float(sys.argv[4]) if FG else 40; S = "2011-01-04" if FG else "2001-01-02"
v = fred.reindex(cal, method="ffill").to_numpy(); ks = P["^KS11"].close.reindex(cal).ffill().to_numpy()
on = ((v <= LV) if FG else (v >= LV)) & (cal >= S)
k = np.flatnonzero(on); ep = np.full(N, -1); ep[k] = np.cumsum(np.r_[True, np.diff(k) > 60]) - 1; E = ep.max() + 1
rows, base = [], []
for r in x["universe"].itertuples():
    d = P.get(r.Code + (".KS" if r.mkt == "KOSPI" else ".KQ"))
    if d is None: continue
    d = d[(d[["open", "high", "low", "close"]] > 0).all(axis=1) & d.index.isin(cal)]
    if len(d) < 90: continue
    i = cal.get_indexer(d.index); s = signals(d); o, c, vol, h, l = (d[q].to_numpy(float) for q in ("open", "close", "volume", "high", "low")); n = len(c)
    e = np.r_[o[1:], np.nan]; lim = np.where(d.index[1:] < "2015-06-15", 1.145, 1.29)
    e[np.r_[(vol[1:] <= 0) | ((h[1:] == l[1:]) & (o[1:] >= c[:-1] * lim)), True]] = np.nan
    brk = np.r_[0, np.cumsum(np.r_[False, np.abs(c[1:] / c[:-1] - 1) > np.where(d.index[1:] < "2015-06-15", 0.155, 0.305)])]
    t = np.flatnonzero(on[i] & s.m20.notna().to_numpy() & (vol > 0))
    if len(t) == 0: continue
    f = pd.DataFrame({"i": i[t], "ep": ep[i[t]], "mkt": r.mkt, "pb": thin(pd.Series(s.sig.to_numpy(bool) & on[i]))[t]})
    for H in HS:
        g = t + H; good = (g < n); j = np.minimum(g, n - 1)
        good &= brk[j + 1] - brk[np.maximum(t - 59, 0)] == 0
        f[f"r{H}"] = np.where(good, c[j] / e[t] - 1 - COST, np.nan)
    base.append(f)
b = pd.concat(base, ignore_index=True)
for H in HS: b[f"x{H}"] = b[f"r{H}"] - b.groupby(["i", "mkt"])[f"r{H}"].transform("mean")
pb = b[b.pb]
kr = {H: np.array([ks[a + 1 + H] / ks[a + 1] - 1 if a + 1 + H < N else np.nan for a in range(N)]) for H in HS}
pd.set_option("display.width", 250); pd.set_option("display.max_columns", 40); pd.set_option("display.unicode.east_asian_width", True)
A = (np.arange(N) >= cal.searchsorted(pd.Timestamp(S)))
print(f"공포탐욕<={LV:g} 신호일" if FG else "VIX>=40 신호일", len(k), "국면", E)
out = []
for H in HS:
    q = pb[pb[f"r{H}"].notna()]; m = b.groupby("i")[f"r{H}"].mean()
    out.append({"보유": H, "눌림목건수": len(q), "승률%": (q[f"r{H}"] > 0).mean() * 100, "눌림목평균%": q[f"r{H}"].mean() * 100, "중앙값%": q[f"r{H}"].median() * 100, "같은날 전종목%": (q[f"r{H}"] - q[f"x{H}"]).mean() * 100, "초과%p": q[f"x{H}"].mean() * 100,
                "초과+국면": f'{(q.groupby("ep")[f"x{H}"].mean() > 0).sum()}/{q.ep.nunique()}', "전종목 매일매수%": m.mean() * 100, "코스피 매일매수%": np.nanmean(kr[H][on]) * 100, "코스피 아무날%": np.nanmean(kr[H][A]) * 100})
print("\n## 전체(신호일 모두)\n" + pd.DataFrame(out).round(2).to_string(index=False))
out = []
for z in range(E):
    a = np.flatnonzero(ep == z); f = a[0]; q = pb[pb.ep == z]; w = ks[f + 1:f + 252] / ks[f + 1] - 1
    out.append({"첫날": str(cal[f].date()), "끝날": str(cal[a[-1]].date()), "일수": len(a), ("최저지수" if FG else "최고VIX"): v[a].min() if FG else v[a].max(), "눌림목건수": len(q), "눌림목20일%": q.r20.mean() * 100, "초과20%p": q.x20.mean() * 100, "눌림목120일%": q.r120.mean() * 100, "초과120%p": q.x120.mean() * 100}
               | {f"코스피첫날{H}일%": kr[H][f] * 100 for H in HS} | {"1년내 최저%": w.min() * 100, "최저까지일": int(w.argmin())})
T = pd.DataFrame(out); print("\n## 국면별\n" + T.round(1).to_string(index=False))
c = T.filter(like="코스피첫날"); print("\n첫날 매수 평균\n", c.mean().round(1).to_dict(), "\n플러스", {q: f"{(c[q] > 0).sum()}/{c[q].notna().sum()}" for q in c}, "\n중앙값", c.median().round(1).to_dict())
kk = {H: [np.nanmean(kr[H][ep == z]) * 100 for z in range(E)] for H in HS}
print("국면마다 신호일 매일 나눠 산 평균(국면 동일비중)", {H: round(float(np.nanmean(a)), 1) for H, a in kk.items()}, "플러스", {H: f"{(np.array(a) > 0).sum()}/{np.isfinite(a).sum()}" for H, a in kk.items()})
rng = np.random.default_rng(0); print("코스피 첫날 매수 - 아무날, 국면 재추출 95%", {H: (np.percentile(rng.choice(c[f"코스피첫날{H}일%"].dropna(), (5000, c[f"코스피첫날{H}일%"].notna().sum())).mean(1), [2.5, 97.5]) - np.nanmean(kr[H][A]) * 100).round(1).tolist() for H in HS})
z0 = cal.searchsorted(pd.Timestamp(S)); held = np.zeros(N, bool)
for a in k: held[a + 2:a + 2 + 250] = True                      # 마지막 40 이상 신호 뒤 250일까지 보유, 나머지는 현금
r = np.r_[0, ks[1:] / ks[:-1] - 1]; e = np.cumprod(1 + np.where(held, r, 0)[z0:]); y = len(e) / 246
print("현금 대기 후 1년 보유: 연복리%", round((e[-1] ** (1 / y) - 1) * 100, 2), "낙폭%", round((e / np.maximum.accumulate(e) - 1).min() * 100, 1), "시장에 있던 비율%", round(held[z0:].mean() * 100, 1))
e = ks[z0:] / ks[z0]; print("코스피 보유: 연복리%", round((e[-1] ** (1 / y) - 1) * 100, 2), "낙폭%", round((e / np.maximum.accumulate(e) - 1).min() * 100, 1))
pre = pd.to_datetime(T["첫날"]) < "2025-01-01"; z1 = cal.searchsorted(pd.Timestamp(T["첫날"][~pre].iloc[0]))                 # 2025년 국면 직전까지만
for nm, w in (("대기 후 1년 보유", np.where(held, r, 0)), ("코스피 보유", r)):
    e = np.cumprod(1 + w[z0 + 1:z1]); print(f"{cal[z1].date()} 이전까지", nm, "연복리%", round((e[-1] ** (246 / len(e)) - 1) * 100, 2), "낙폭%", round((e / np.maximum.accumulate(e) - 1).min() * 100, 1))
print("2025년 이후 국면 뺀 첫날 매수 평균", c[pre].mean().round(1).to_dict(), "아무 날(그 전에 끝난 것)", {H: round(np.nanmean(kr[H][z0:z1 - H]) * 100, 1) for H in HS})
