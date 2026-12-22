"""실제 기록 / 네이버 재계산 / 정규장 재계산의 신호와 성과 비교 → research/kr_regular/summary.json"""
import collections, gzip, json
from pathlib import Path
import numpy as np
R = Path(__file__).resolve().parents[1] / "research"
S = "406db561327735b34334"
L = lambda v: json.loads(gzip.open(R / "kr_regular" / f"{v}.json.gz").read())
nav, reg = L("naver"), L("regular")
act = json.loads((R / "kr.json").read_text())
A = {"actual": [s for s in act["signals"] if s["date"] <= "2026-12-21"], "naver": nav["signals"], "regular": reg["signals"]}
rng = np.random.default_rng(7)
def stat(sig, g, h):
    v = [(s["date"], s["outcomes"][h]) for s in sig if s["group"] == g and s["outcomes"].get(h, {}).get("status") == "complete"]
    if not v: return {"n": 0}
    x = np.array([o["excessPct"] for _, o in v]); d = np.array([a for a, _ in v]); u = sorted(set(d)); by = [x[d == k] for k in u]
    b = [np.concatenate([by[i] for i in rng.integers(0, len(by), len(by))]).mean() for _ in range(2000)] if len(by) > 1 else [np.nan]
    return {"n": len(x), "days": len(u), "mean": round(float(x.mean()), 2), "median": round(float(np.median(x)), 2), "winPct": round(float((x > 0).mean() * 100)), "ci": [round(float(q), 2) for q in np.nanpercentile(b, [2.5, 97.5])],
            "ret": round(float(np.mean([o["returnPct"] for _, o in v])), 2)}
out = {"stats": {k: {g: {h: stat(v, g, h) for h in ("5", "20", "60")} for g in ("TREND", "EXP_READY", "READY", "GO", "EXP_GO")} for k, v in A.items()}}
key = lambda s: (s["code"], s["group"], s["date"])
K = {k: {key(s): s for s in v} for k, v in A.items()}
out["overlap"] = {f"{a}/{b}": {g: [sum(x[1] == g for x in K[a]), sum(x[1] == g for x in K[b]), sum(x[1] == g for x in set(K[a]) & set(K[b]))] for g in ("TREND", "EXP_READY")} for a, b in (("actual", "naver"), ("naver", "regular"), ("actual", "regular"))}
def near(a, b, n=3):
    dates = sorted(nav["flags"]); ix = {d: i for i, d in enumerate(dates)}; c = collections.defaultdict(list)
    for x in K[b]: c[x[:2]].append(ix[x[2]])
    m = [x for x in K[a] if x[1] == "TREND"]; return round(sum(any(abs(ix.get(x[2], -99) - j) <= n for j in c[x[:2]]) for x in m) / len(m) * 100)
out["near3"] = {"actual→naver": near("actual", "naver"), "naver→regular": near("naver", "regular")}
same = {}
for h in ("5", "20", "60"):
    d = [K["regular"][k]["outcomes"][h]["excessPct"] - K["naver"][k]["outcomes"][h]["excessPct"] for k in set(K["naver"]) & set(K["regular"]) if k[1] == "TREND" and K["naver"][k]["outcomes"].get(h, {}).get("status") == K["regular"][k]["outcomes"].get(h, {}).get("status") == "complete"]
    same[h] = {"n": len(d), "meanDiff": round(float(np.mean(d)), 2), "absDiff": round(float(np.mean(np.abs(d))), 2)} if d else {"n": 0}
out["sameSignalDiff"] = same
F = collections.Counter(); T = collections.Counter()
for d in nav["flags"]:
    for c, a in nav["flags"][d].items():
        b = reg["flags"][d].get(c)
        if not b or a[6] != "OK" or b[6] != "OK": continue
        T["n"] += 1
        for i, k in ((1, "trend"), (2, "setup"), (3, "entry"), (4, "exit")): F[k] += a[i] != b[i]
out["dailyFlagChangePct"] = {k: round(v / T["n"] * 100, 2) for k, v in F.items()}; out["stockDays"] = T["n"]
(R / "kr_regular" / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
for k, v in out["stats"].items():
    for g, z in v.items(): print(k, g, z)
print({k: v for k, v in out.items() if k != "stats"})
