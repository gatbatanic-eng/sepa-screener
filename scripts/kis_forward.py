"""Offline validation: python scripts/kis_forward.py private_bars.csv docs/kis
CSV fields date (YYYYMMDD),code,open,close. Use consistent adjusted prices
and a complete KRX calendar via KOSPI rows. Include finalized sessions only.
Gross event returns, not portfolio returns. Keep inputs and output private.
"""
import csv
import json
import math
import sys
from pathlib import Path


def price(row, field):
    try:
        value = float(row[field])
        if math.isfinite(value) and value > 0:
            return value
    except (KeyError, TypeError, ValueError):
        pass
    return None


def evaluate(snapshot, bars, calendar):
    slot = snapshot['slot']
    if slot not in ('1510', '1600', '1800', '2030'):
        raise ValueError('scheduled snapshots only')
    seen = set()
    for batch in [*snapshot.get('history', []), snapshot]:
        day = batch['session']
        codes = batch['ranking']
        if day in seen or day not in calendar or len(set(codes)) != len(codes):
            raise ValueError('duplicate or missing signal date, or duplicate code')
        seen.add(day)
        pos = calendar.index(day)
        for horizon in (1, 5, 20):
            if pos + horizon >= len(calendar):
                yield dict(slot=slot, date=day, horizon=horizon, status='pending')
                continue
            entry, exit_day = calendar[pos + 1], calendar[pos + horizon]

            def change(code):
                start = price(bars.get((entry, code)), 'open')
                end = price(bars.get((exit_day, code)), 'close')
                return end / start - 1 if start and end else None

            benchmark = change('KOSPI')
            if benchmark is None:
                raise ValueError('missing benchmark')
            for rank, code in enumerate(codes, 1):
                ret = change(code)
                yield dict(slot=slot, date=day, horizon=horizon, entry=entry,
                           exit=exit_day, code=code, rank=rank,
                           partial=batch['checked'] < batch['outside'],
                           status='missing' if ret is None else 'ok',
                           gross=ret, kospi=benchmark,
                           excess=None if ret is None else ret - benchmark)


if __name__ == '__main__':
    bars = {}
    with open(sys.argv[1], encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            key = row['date'], row['code']
            if key in bars:
                raise ValueError('duplicate bar')
            bars[key] = row
    calendar = sorted(d for d, c in bars if c == 'KOSPI')
    for slot in ('1510', '1600', '1800', '2030'):
        path = Path(sys.argv[2]) / (slot + '.json')
        if not path.exists():
            print(json.dumps(dict(slot=slot, status='missing_snapshot')))
            continue
        snapshot = json.loads(path.read_bytes())
        if snapshot['slot'] != slot:
            raise ValueError('slot mismatch')
        for item in evaluate(snapshot, bars, calendar):
            print(json.dumps(item, allow_nan=False))
