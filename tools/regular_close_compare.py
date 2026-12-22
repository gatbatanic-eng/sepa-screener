import pandas as pd, requests, screening, kr_regular_close as rc
pd.set_option("display.width", 250, "display.max_columns", 30)
for code, m in (("000660", "KOSPI"),):
    y = rc.fetch_yahoo(code, m); raw = screening._fetch_price_history(code, "2024-07-01", m); new = rc.merge_regular(raw, y, code)
    print("@", new.attrs, len(raw), len(new)); j = raw.join(new, rsuffix="_n").loc["2026-09-14":]
    d = j[(j.Close - j.Close_n).abs() / j.Close > .02]; print("@ 2% 넘게 바뀐 날\n", d.to_string()); print("@ 결측\n", new[new.isna().any(axis=1)].to_string()); print("@ 최근\n", j.tail(5).to_string())
    print("@ 야후 빠진 날", [str(x.date()) for x in raw.loc["2026-09-14":].index if x not in y.index])
    import logging; logging.disable(0)
