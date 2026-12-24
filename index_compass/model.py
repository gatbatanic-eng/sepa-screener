"""3·4단계: 규칙 점수, 국면, 확률 모델(전진 검증). 학습은 정답이 확정된 행만 쓴다."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .labels import matured

EPS = 1e-4


def logit(p):
    p = np.clip(p, EPS, 1 - EPS)
    return np.log(p / (1 - p))


# ------------------------------------------------------------ 신호·점수
def panel_features(feat: pd.DataFrame, sid: str, cfg: dict) -> pd.DataFrame:
    x = feat.copy()
    kr = cfg["assets"][sid]["calendar"] == "XKRX"
    x["FX"] = x["USDKRW_chg20"] if kr else x["DXY_chg20"]
    x["RS"] = x[cfg["model"]["rs_signal"][sid]]
    return x


def rule_score(x: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """점수 합계와 국면. 신호가 하나라도 비면 결측으로 둔다."""
    m = cfg["model"]
    pts = pd.DataFrame(index=x.index)
    for c, spec in m["score"].items():
        v = x[c].to_numpy(float)
        p = np.array(spec["points"], float)[np.searchsorted(spec["edges"], v, side="right")]
        pts[c] = np.where(np.isnan(v), np.nan, p)
    out = pd.DataFrame({"score": pts.sum(axis=1, skipna=False)})
    r = m["regime"]
    panic = (x["VIX_lvl"] >= r["panic_vix"]) | ((x["dd_252"] <= r["panic_dd"]) & (x["VIX_pct3y"] >= r["panic_vix_pct"]))
    reg = np.select([panic, out["score"] >= r["risk_on_min"], out["score"] <= r["risk_off_max"]],
                    ["panic", "risk_on", "risk_off"], "neutral")
    out["regime"] = pd.Series(reg, index=x.index, dtype=object).where(out["score"].notna() & x["VIX_lvl"].notna())
    out["panic"] = panic.astype(float).where(out["regime"].notna())
    return out


def regime_weights(regime: pd.Series, lab: pd.DataFrame, train: pd.Series, cfg: dict) -> dict:
    c = cfg["model"]["regime_weight"]
    ex = (lab["R20"] - lab["cash20"])[train]
    reg = regime[train]
    w = {}
    for k, prior in c["prior"].items():
        e = ex[reg == k].dropna()
        n = len(e) / 20
        if len(e) < 2 or e.var() == 0:
            w[k] = prior
            continue
        data = float(np.clip(e.mean() / (c["risk_aversion"] * e.var()), 0.2, 1.0))
        w[k] = (n * data + c["prior_strength"] * prior) / (n + c["prior_strength"])
    return w


# ------------------------------------------------------------ 로지스틱(L2, 뉴턴법)
class Logit:
    def __init__(self, l2: float):
        self.l2 = l2

    def fit(self, X, y):
        self.mu, self.sd = X.mean(0), X.std(0)
        self.sd = np.where(self.sd > 0, self.sd, 1.0)
        Z = np.column_stack([np.ones(len(X)), (X - self.mu) / self.sd])
        pen = np.full(Z.shape[1], float(self.l2)); pen[0] = 0.0
        b = np.zeros(Z.shape[1]); b[0] = logit(y.mean())
        if 0 < y.mean() < 1:
            for _ in range(50):
                p = 1 / (1 + np.exp(-Z @ b))
                H = (Z * (p * (1 - p))[:, None]).T @ Z + np.diag(pen + 1e-9)
                step = np.linalg.solve(H, Z.T @ (y - p) - pen * b)
                b += np.clip(step, -3, 3)
                if np.abs(step).max() < 1e-7:
                    break
        self.b = b
        return self

    def predict(self, X):
        Z = np.column_stack([np.ones(len(X)), (X - self.mu) / self.sd])
        return 1 / (1 + np.exp(-Z @ self.b))


def fit_predict(X: pd.DataFrame, y: pd.Series, train: pd.Series, pred_mask, l2: float) -> pd.Series:
    """신호가 빈 예측 행은 학습 기준 확률."""
    ok = train & X.notna().all(axis=1)
    out = pd.Series(float(y[train].mean()), index=X.index[pred_mask])
    XP = X[pred_mask]
    good = XP.notna().all(axis=1)
    if ok.sum() > 100 and good.any():
        out[good] = Logit(l2).fit(X[ok].to_numpy(float), y[ok].to_numpy(float)).predict(XP[good].to_numpy(float))
    return out


def train_mask(lab, label, dec, year, start) -> pd.Series:
    """year 첫 판단 시각 '전에' 정답이 확정된 행."""
    t0 = dec[dec.index.year >= year].iloc[0]
    return matured(lab, label, t0) & (lab.index >= start)


def tune_logit(x, lab, label, dec, year, start, cfg):
    """학습 구간 안쪽 전진 검증(라벨 성숙 규칙 동일)으로 신호 묶음과 규제 강도를 고른다."""
    c = cfg["model"]["logit"]
    outer = train_mask(lab, label, dec, year, start)
    lo = max(start.year + c["inner_min_train_years"], year - c["inner_years"])
    best = None
    for name, cols in c["feature_sets"].items():
        for l2 in c["l2_grid"]:
            se = n = 0.0
            for vy in range(lo, year):
                tr = train_mask(lab, label, dec, vy, start)
                va = outer & (lab.index.year == vy)
                if tr.sum() < 200 or not va.any():
                    continue
                p = fit_predict(x[cols], lab[label], tr, va.to_numpy(), l2)
                se += float(((p - lab[label][va]) ** 2).sum()); n += len(p)
            s = se / n if n else np.inf
            if best is None or s < best[0] - 1e-12:
                best = (s, name, l2)
    return best[1], best[2]


MODELS = ["base", "simple", "rule", "logit"]


def walk_forward(x, score, lab, dec, label, years, start, cfg):
    """연도별 예측. 반환: 예측표(모델 열), 학습 구간 내 예측(연도→표), 선택 기록."""
    outs, insample, picks = [], {}, []
    rx = score[["score", "panic"]]
    for yr in years:
        tr = train_mask(lab, label, dec, yr, start)
        te = lab.index.year == yr
        if tr.sum() < 200 or not te.any():
            continue
        span = te | ((lab.index >= start) & (lab.index.year < yr))
        fs, l2 = tune_logit(x, lab, label, dec, yr, start, cfg)
        y = lab[label]
        P = pd.DataFrame({"base": float(y[tr].mean()),
                          "simple": fit_predict(x[["trend_200", "vol_20"]], y, tr, span, 1.0),
                          "rule": fit_predict(rx, y, tr, span, 1.0),
                          "logit": fit_predict(x[cfg["model"]["logit"]["feature_sets"][fs]], y, tr, span, l2)},
                         index=lab.index[span])
        outs.append(P[P.index.year == yr])
        insample[yr] = P[P.index.year < yr]
        picks.append({"연도": yr, "학습행": int(tr.sum()), "신호묶음": fs, "L2": l2, "기준확률": round(float(y[tr].mean()), 4)})
    return pd.concat(outs), insample, pd.DataFrame(picks)


# ------------------------------------------------------------ 평가
def auc(y, p):
    y = np.asarray(y); n1 = y.sum(); n0 = len(y) - n1
    if n1 == 0 or n0 == 0:
        return np.nan                       # 한쪽 결과만 있으면 미정
    r = pd.Series(np.asarray(p)).rank().to_numpy()
    return float((r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def bss(y, p, b):
    d = ((b - y) ** 2).mean()
    return np.nan if d == 0 else float(1 - ((p - y) ** 2).mean() / d)


def evaluate(P: pd.DataFrame, y: pd.Series, gap: float) -> list[dict]:
    y = y.reindex(P.index); ok = y.notna(); P, y = P[ok], y[ok]
    rows = []
    for m in MODELS:
        p, b = P[m], P["base"]
        r = {"모델": m, "표본": len(y), "브라이어": round(float(((p - y) ** 2).mean()), 5), "개선도": bss(y, p, b)}
        yrs = sorted(set(y.index.year))
        r["한 해 제외 최소 개선도"] = min(bss(y[y.index.year != k], p[y.index.year != k], b[y.index.year != k]) for k in yrs)
        r["개선된 해"] = f"{sum(bss(y[y.index.year == k], p[y.index.year == k], b[y.index.year == k]) > 0 for k in yrs)}/{len(yrs)}"
        r["AUC"] = auc(y, p) if m != "base" else np.nan
        if m != "base":
            c = Logit(0.0).fit(logit(p.to_numpy())[:, None], y.to_numpy(float))
            r["보정 기울기"] = float(c.b[1] / c.sd[0]); r["보정 절편"] = float(c.b[0] - c.b[1] * c.mu[0] / c.sd[0])
            al = (logit(p) - logit(b)) >= gap
            r["경보일"] = int(al.sum())
            r["경보 정밀도"] = float(y[al].mean()) if al.any() else np.nan
            r["경보 재현율"] = float(y[al].sum() / y.sum()) if y.sum() else np.nan
            r["합격"] = bool(r["개선도"] > 0 and r["한 해 제외 최소 개선도"] > 0)
        rows.append(r)
    return rows


def reliability(P, y, model):
    y = y.reindex(P.index); ok = y.notna()
    g = pd.cut(P[model][ok], np.arange(0, 1.01, 0.1), include_lowest=True)
    t = pd.DataFrame({"g": g, "p": P[model][ok], "y": y[ok]}).groupby("g", observed=True).agg(
        표본=("y", "size"), 평균예측=("p", "mean"), 실제빈도=("y", "mean")).reset_index(names="구간")
    return t.assign(모델=model)
