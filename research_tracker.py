"""Durable SEPA observations and close-to-close forward research (not trades)."""
from __future__ import annotations
import argparse
import gzip
import hashlib
import json
import math
import os
import subprocess
import re
from dataclasses import asdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
HORIZONS = (5, 20, 60)
GROUPS = ('TREND', 'READY', 'GO', 'EXP_READY', 'EXP_GO')
STRATEGY_FAMILY = 'sepa-v2'

def source_commit():
    """The checked-out source may be newer than the queued event SHA."""
    try:
        sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True, timeout=5).strip()
        if re.fullmatch(r'[a-f0-9]{40}', sha):
            return sha
    except (OSError, subprocess.SubprocessError):
        pass
    return None  # event SHA cannot prove the actual checked-out source


def packed(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)

def digest(obj):
    return hashlib.sha256(packed(obj).encode()).hexdigest()[:20]

def strategy_series_id(strategy):
    """Stable research series: implementation-only edits must not restart observations."""
    return digest({'family': STRATEGY_FAMILY, 'config': strategy.get('config', {})})

def positive(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0

def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(packed(obj), encoding='utf-8')
    tmp.replace(path)

def series_prices(series):
    return {str(d)[:10]: float(v) for d, v in series.items() if positive(v)}


def align_latest_rows(rows, sessions, market):
    """Keep true quote dates and quarantine mismatches from live decisions.

    Historical episodes/outcomes are untouched. Do not turn a missing quote or
    a stale quote into a negative membership observation.
    """
    result = []
    for original in rows:
        row = dict(original)
        benchmark = row.get('market') if market == 'kr' else 'US'
        expected = sessions.get(benchmark)
        observed = row.get('priceAsOf')
        row['benchmarkAsOf'] = expected
        row['dataFreshness'] = ('CURRENT' if expected and observed == expected else
                                'MISSING' if not observed or not expected else
                                'STALE' if observed < expected else 'AHEAD')
        if row['dataFreshness'] != 'CURRENT':
            row['status'] = 'UNKNOWN'
            row['reason'] = f'시세 기준일 불일치 (종목 {observed or "없음"}, 지수 {expected or "없음"})'
            for flag in ('aggressiveGo', 'aggressiveWatch', 'rangeGo', 'rangeWatch', 'reboundWatch'):
                if flag in row:
                    row[flag] = None
        result.append(row)
    return result

def export_inputs(frame, ohlcv, benchmarks, cfg, market):
    """Called in producer while original complete price frames still exist."""
    from generate_dashboard import COLUMN_MAP
    rows = json.loads(frame.rename(columns=COLUMN_MAP).to_json(orient='records', force_ascii=False))
    prices = {str(c): series_prices(df['Close']) for c, df in ohlcv.items()}
    for row in rows:
        row['code'] = str(row['code']).zfill(6) if market == 'KR' else str(row['code'])
        row['priceAsOf'] = max(prices.get(row['code'], {}), default=None)
    config = asdict(cfg)
    source = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted((ROOT / 'sepa').glob('*.py'))}
    source['screening.py'] = hashlib.sha256((ROOT / 'screening.py').read_bytes()).hexdigest()
    strategy = {'config': config, 'source': source}
    payload = {'schemaVersion': 1, 'market': market.lower(), 'rows': rows,
               'prices': prices, 'benchmarks': {k: series_prices(v) for k, v in benchmarks.items()},
               'strategy': strategy, 'strategyId': digest(strategy),
               'strategySeriesId': strategy_series_id(strategy),
               'recordedAt': datetime.now(timezone.utc).isoformat(),
               'sourceCommit': source_commit(), 'runId': os.getenv('GITHUB_RUN_ID')}
    write_json(ROOT / 'output' / f'research_input_{market.lower()}.json', payload)
    from range_screen import export_range
    try:
        export_range(payload, ohlcv)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception("박스권 지표 내보내기 실패: %s", exc)
    from aggressive_screen import export_aggressive
    try:
        export_aggressive(payload, ohlcv)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception("공격형 모멘텀 지표 내보내기 실패: %s", exc)
    from rebound_screen import export_rebound
    try:
        export_rebound(payload, ohlcv)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception("소형 고변동 반등 관찰 지표 내보내기 실패: %s", exc)
    from risk_screen import export_risk
    export_risk(payload, ohlcv)  # 중소형 위험 신호 개수(표시 전용). 실패는 안에서 처리하며 그날은 화면에서 열이 사라진다

def outcome(signal, prices, benchmark, horizon):
    dates = sorted(d for d in benchmark if d > signal['date'])
    base = {'status': 'pending', 'observedSessions': min(len(dates), horizon)}
    if len(dates) < horizon:
        return base
    window = dates[:horizon]
    base.update(status='unavailable', targetDate=window[-1])
    start, end = prices.get(signal['date']), prices.get(window[-1])
    b0, b1 = benchmark.get(signal['date']), benchmark.get(window[-1])
    if not all(positive(v) for v in (start, end, b0, b1)):
        return dict(base, reason='기준일 또는 목표 거래일 가격 누락')
    ret, bench = (end/start-1)*100, (b1/b0-1)*100
    values = [prices.get(d) for d in window]
    complete = all(positive(v) for v in values)
    excursions = [(v/start-1)*100 for v in values] if complete else []
    result = dict(base, status='complete', returnPct=ret, benchmarkPct=bench, excessPct=ret-bench,
                  maxUpPct=max(0, *excursions) if complete else None,
                  maxDownPct=min(0, *excursions) if complete else None,
                  pathStatus='complete' if complete else 'missing', baselineClose=start,
                  baselineRevised=abs(start / signal['originalClose'] - 1) > 0.0001)
    if str(signal.get('group', '')).startswith('AGGR_'):
        pivot = signal.get('attributes', {}).get('breakoutLevel')
        stop = signal.get('attributes', {}).get('referenceStop')
        first_two = [prices.get(d) for d in window[:2]]
        result['fastFail'] = bool(positive(pivot) and any(positive(v) and v < pivot for v in first_two))
        result['stopTriggered'] = bool(positive(stop) and any(positive(v) and v <= stop for v in values))
        if horizon >= 5:
            day5 = prices.get(window[4]) if len(window) >= 5 else None
            result['timeStop'] = bool(positive(day5) and (day5 / start - 1) * 100 < 3)
        result['trackingState'] = ('STOP_TRIGGERED' if result['stopTriggered'] else
                                   'FAST_FAIL' if result['fastFail'] else
                                   'TIME_STOP' if result.get('timeStop') else 'ACTIVE')
    return result

def experimental_ready(row):
    """실험형 셋업: 기존 추세·베이스·수축을 유지하고 ATR/거래량 중 하나를 완화."""
    required = ('trendOk', 'baseLength', 'contractionCount', 'atrContraction', 'volDryup')
    if any(row.get(k) is None for k in required):
        return None
    return bool(
        row['trendOk'] is True
        and row['baseLength'] >= 20
        and row['contractionCount'] >= 2
        and (row['atrContraction'] <= 0.95 or row['volDryup'] <= 0.85)
    )


def membership(row, group):
    if row.get('status') != 'OK':
        return None
    if row.get('inUniverse') is False:
        return False
    if row.get('inUniverse') is not True:
        return None
    if group.startswith('RANGE_'):
        return row.get('rangeWatch' if group == 'RANGE_WATCH' else 'rangeGo')
    if group.startswith('AGGR_'):
        return row.get('aggressiveWatch' if group == 'AGGR_WATCH' else 'aggressiveGo')
    if group == 'REB_WATCH':
        value = row.get('reboundWatch')
        return value if isinstance(value, bool) else None
    if group == 'GO':
        entry = row.get('entryState')
        return entry in ('GO_BREAKOUT', 'GO_PULLBACK') if entry else None
    if group in ('EXP_READY', 'EXP_GO'):
        ready = experimental_ready(row)
        if ready is None:
            return None
        if group == 'EXP_READY':
            return ready
        return bool(ready and (row.get('confirmedBo') is True or row.get('pullback') is True))
    value = row.get('trendOk' if group == 'TREND' else 'setupReady')
    return value if isinstance(value, bool) else None

def session_closed(day, recorded_at, market):
    local = datetime.fromisoformat(recorded_at).astimezone(ZoneInfo('Asia/Seoul' if market == 'kr' else 'America/New_York'))
    return day < local.date().isoformat() or (day == local.date().isoformat() and (local.hour, local.minute) >= ((15, 40) if market == 'kr' else (16, 10)))

def reject_unclosed(state, market):
    bad = {k: d for k, d in state.get('days', {}).items() if not session_closed(d['date'], d['recordedAt'], market)}
    if not bad:
        return
    snapshots = {d['snapshot'] for d in bad.values()}
    state.setdefault('excludedObservations', {}).update(bad)
    state['days'] = {k: d for k, d in state['days'].items() if k not in bad}
    rejected = [s for s in state['signals'] if s['snapshot'] in snapshots]
    state['signals'] = [s for s in state['signals'] if s['snapshot'] not in snapshots]
    for signal in rejected:
        identity = signal.get('strategySeriesId') or signal['strategyId']
        state['membership'].pop(f"{identity}:{signal['code']}:{signal['group']}", None)
    state['latestSession'] = max((d['date'] for d in state['days'].values()), default='')

KR_AFTER_MARKET = ('2026-09-14', '2026-12-21')   # 이 기간 한국 기록의 가격에는 애프터마켓 거래가 섞여 있다

def mark_price_basis(state, market):
    """한국 기록에 가격 기준을 적는다. 가격·신호·성과 값은 바꾸지 않는다.

    네이버 일봉이 애프터마켓 가격을 종가로 준 기간(2026-09-14~12-21)에 관측한 날과 그 기간에 확정된 성과는
    after-market, 그 뒤는 regular(정규장 15:30)다. 정규장 기준 재계산은 research/kr_regular/에 따로 있다.
    """
    if market != 'kr':
        return state
    first, last = KR_AFTER_MARKET
    for day in state.get('days', {}).values():
        if day['date'] >= first:
            day['priceBasis'] = 'after-market' if day['date'] <= last else 'regular'
    for signal in state.get('signals', []):
        for result in signal.get('outcomes', {}).values():
            if result.get('status') == 'complete' and signal['date'] >= first:
                result['priceBasis'] = 'after-market' if result['targetDate'] <= last else 'regular'
    state['priceBasisNote'] = ('한국 종가 기준 변경: 2026-09-14~2026-12-21 기록은 애프터마켓 가격이 섞인 네이버 일봉, 2026-12-22부터 정규장(15:30) 종가. '
                               '같은 기간의 정규장 기준 재계산은 research/kr_regular/ 참고')
    return state

def _outcome_rank(signal):
    outcomes = signal.get('outcomes', {})
    return (sum(o.get('status') == 'complete' for o in outcomes.values()),
            sum(o.get('observedSessions', 0) for o in outcomes.values()))

def migrate_strategy_series(state):
    """Annotate and consolidate historical source-only versions without deleting outcomes."""
    versions = state.setdefault('strategies', {})
    series_for = {}
    aliases = {}
    for version_id, strategy in versions.items():
        series = strategy.get('seriesId') or strategy_series_id(strategy)
        strategy['seriesId'] = series
        series_for[version_id] = series
        aliases[version_id] = series

    days = list(state.get('days', {}).values())
    canonical = {}
    series_recency = {}
    for day in days:
        old_series = day.get('strategySeriesId') or day.get('strategyId')
        series = series_for.get(day.get('strategyId')) or aliases.get(old_series, old_series)
        aliases[old_series] = series
        day['strategySeriesId'] = series
        rank = (day.get('date', ''), day.get('recordedAt', ''), day.get('rows', 0))
        series_recency[old_series] = max(series_recency.get(old_series, ('', '', 0)), rank)
        key = f"{series}:{day['date']}"
        old = canonical.get(key)
        if old is None or (day.get('rows', 0), day.get('recordedAt', '')) > (old.get('rows', 0), old.get('recordedAt', '')):
            canonical[key] = day
    if days:
        state['days'] = canonical

    merged = {}
    for signal in state.get('signals', []):
        old_series = signal.get('strategySeriesId') or signal.get('strategyId')
        series = series_for.get(signal.get('strategyId')) or aliases.get(old_series, old_series)
        aliases[old_series] = series
        signal['strategySeriesId'] = series
        signal['id'] = digest([series, signal.get('code'), signal.get('group'), signal.get('date')])
        key = (series, signal.get('code'), signal.get('group'), signal.get('date'))
        old = merged.get(key)
        if old is None or _outcome_rank(signal) > _outcome_rank(old):
            merged[key] = signal
    if state.get('signals'):
        state['signals'] = list(merged.values())

    # Strategy-series corrections (for example an experimental exporter that
    # accidentally inherited the parent SEPA series) must also move live
    # membership. Prefer the most recently observed source series when aliases
    # overlap so the migration does not reopen an already active episode.
    members = state.setdefault('membership', {})
    migrated_members = {}
    member_ranks = {}
    for key, value in members.items():
        prefix, sep, suffix = key.partition(':')
        if not sep:
            migrated_members[key] = value
            continue
        target = aliases.get(prefix, prefix)
        migrated_key = f'{target}:{suffix}'
        rank = series_recency.get(prefix, ('', '', 0))
        if migrated_key not in migrated_members or rank >= member_ranks.get(migrated_key, ('', '', 0)):
            migrated_members[migrated_key] = value
            member_ranks[migrated_key] = rank
    state['membership'] = migrated_members

def process(payload, state, root=ROOT):
    market, strategy = payload['market'], payload['strategyId']
    # Register the incoming strategy before migration. When a producer fixes an
    # incorrectly inherited series identifier, all source-only versions with
    # the same numerical config are redirected to the corrected stable series.
    series = payload.get('strategySeriesId') or strategy
    versions = state.setdefault('strategies', {})
    versions[strategy] = json.loads(packed(payload['strategy']))
    versions[strategy]['seriesId'] = series
    if payload.get('strategySeriesId'):
        family = strategy_series_id(payload['strategy'])
        for stored in versions.values():
            if strategy_series_id(stored) == family:
                stored['seriesId'] = series
    migrate_strategy_series(state)
    # Older tests/importers without the explicit field retain legacy behaviour.
    # Current producers always export the stable series identifier.
    series = versions[strategy].get('seriesId') or series
    reject_unclosed(state, market)
    benchmarks, prices = payload['benchmarks'], payload['prices']
    if not benchmarks or not all(benchmarks.values()):
        raise ValueError('벤치마크 거래일 데이터 없음')
    sessions = {k: max(v) for k, v in benchmarks.items()}
    day = max(sessions.values())
    if not session_closed(day, payload['recordedAt'], market):
        state['deferredAt'] = payload['recordedAt']
        state['deferredReason'] = '정규장 마감 전 입력 제외'
        return state
    payload = dict(payload, rows=align_latest_rows(payload['rows'], sessions, market))
    snapshot = {k: v for k, v in payload.items() if k not in ('prices', 'benchmarks', 'recordedAt', 'runId', 'sourceCommit')}
    snapshot['sessions'] = sessions
    sid = digest(snapshot)
    archive = root / 'research' / 'snapshots' / market / f'{day}-{sid}.json.gz'
    archive.parent.mkdir(parents=True, exist_ok=True)
    if not archive.exists():
        saved = dict(snapshot, recordedAt=payload['recordedAt'], runId=payload.get('runId'), sourceCommit=payload.get('sourceCommit'))
        archive.write_bytes(gzip.compress(packed(saved).encode(), mtime=0))
    state.setdefault('schemaVersion', 1)
    days = state.setdefault('days', {})
    signals = state.setdefault('signals', [])
    members = state.setdefault('membership', {})
    # First valid observation per stock/session is canonical. Late quotes may
    # fill previously stale rows without revising already observed signals.
    key = f'{series}:{day}'
    if day >= state.get('latestSession', ''):
        if key not in days:
            days[key] = {'date': day, 'snapshot': sid, 'strategyId': strategy, 'strategySeriesId': series, 'rows': len(payload['rows']),
                         'recordedAt': payload['recordedAt'], 'sessions': sessions, 'observedCodes': []}
        daily = days[key]
        if 'observedCodes' not in daily:
            # Migration from the former batch-wide freeze uses the retained
            # original snapshot, never today's revised flags.
            prior = root / 'research' / 'snapshots' / market / f'{day}-{daily["snapshot"]}.json.gz'
            try:
                prior_rows = json.loads(gzip.decompress(prior.read_bytes()))['rows']
            except (OSError, ValueError, KeyError):
                # Without the audit snapshot, preserve the former freeze.
                prior_rows = [dict(r, priceAsOf=sessions.get(r.get('market') if market == 'kr' else 'US'))
                              for r in payload['rows']]
            daily['observedCodes'] = sorted({r['code'] for r in prior_rows
                if r.get('priceAsOf') == sessions.get(r.get('market') if market == 'kr' else 'US')
                and any(membership(r, g) is not None for g in payload.get('groups', GROUPS))})
        observed_codes = set(daily['observedCodes'])
        for row in payload['rows']:
            code, benchmark = row['code'], row.get('market') if market == 'kr' else 'US'
            if code in observed_codes or benchmark not in sessions or row.get('priceAsOf') != sessions[benchmark]:
                continue  # stale/missing quotes never create or terminate an episode
            evaluated = False
            for group in payload.get('groups', GROUPS):
                mk = f'{series}:{code}:{group}'
                flag = membership(row, group)
                if flag is None:
                    continue
                evaluated = True
                if flag and not members.get(mk) and positive(row.get('close')):
                    signal = {'id': digest([series, code, group, sessions[benchmark]]), 'code': code,
                              'name': row['name'], 'group': group, 'date': sessions[benchmark],
                              'benchmark': benchmark, 'strategyId': strategy, 'strategySeriesId': series, 'originalClose': row['close'],
                              'snapshot': sid, 'attributes': row, 'outcomes': {}}
                    signals.append(signal)
                members[mk] = flag
            if evaluated:
                observed_codes.add(code)
                if sid != daily['snapshot']:
                    repairs = daily.setdefault('supplementalSnapshots', [])
                    if sid not in repairs:
                        repairs.append(sid)
        daily['observedCodes'] = sorted(observed_codes)
        state['latestSession'] = day
    for signal in signals:
        for horizon in payload.get('horizons', HORIZONS):
            # Freeze validated completed horizons; future data outages cannot erase earned observations.
            existing = signal['outcomes'].get(str(horizon), {})
            p = prices.get(signal['code'], {})
            b = benchmarks.get(signal['benchmark'], {})
            if existing.get('status') == 'complete' or (existing.get('status') == 'unavailable' and signal['date'] not in b):
                continue
            signal['outcomes'][str(horizon)] = outcome(signal, p, b, horizon)
    if 'groups' in payload:
        state['latestRows'] = payload['rows']
        state['groups'] = payload['groups']
        state['horizons'] = payload['horizons']
    state['updatedAt'] = payload['recordedAt']
    state['market'] = market
    state['lastRunId'] = payload.get('runId')
    state['lastSourceCommit'] = payload.get('sourceCommit')
    return state

def supplement_prices(payload, state):
    """Continue following departures from today's universe; never omit failures."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from screening import fetch_price_history
    earliest = {}
    for s in state.get('signals', []):
        if s['code'] not in payload['prices'] and any(s.get('outcomes', {}).get(str(h), {}).get('status') != 'complete' for h in payload.get('horizons', HORIZONS)):
            earliest[s['code']] = min(earliest.get(s['code'], s['date']), s['date'])
    def fetch(code, start):
        frame = fetch_price_history(code, start, market='US') if payload.get('market') == 'us' else fetch_price_history(code, start)
        return series_prices(frame['Close']) if frame is not None and not frame.empty else {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(fetch, c, d): c for c, d in earliest.items()}
        for fut in as_completed(futures):
            try:
                payload['prices'][futures[fut]] = fut.result()
            except Exception:
                payload['prices'][futures[fut]] = {}

def public_view(state):
    return {k: v for k, v in state.items() if k != 'membership'}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--market', choices=['KR', 'US', 'ALL'], default='ALL')
    args = parser.parse_args()
    # Repair any earlier noncanonical intraday observation while retaining its audit archive.
    for existing_market in ('kr', 'us'):
        existing_path = ROOT / 'research' / f'{existing_market}.json'
        if existing_path.exists():
            saved = json.loads(existing_path.read_text())
            reject_unclosed(saved, existing_market)
            write_json(existing_path, saved)
            write_json(ROOT / 'docs' / 'research' / f'{existing_market}.json', public_view(saved))
    markets = ['kr', 'us'] if args.market == 'ALL' else [args.market.lower()]
    # 반등 관찰 그룹은 한국 전용이며 보조 기록이다: 입력이 없으면 경고만 하고 기존 기록은 건드리지 않는다.
    datasets = [m for market in markets for m in (market, 'range_' + market, 'aggressive_' + market)]
    if 'kr' in markets:
        datasets.append('rebound_kr')
    for dataset in datasets:
        market = dataset.rsplit('_', 1)[-1]
        path = ROOT / 'output' / f'research_input_{dataset}.json'
        if not path.exists():
            if dataset.startswith('rebound_'):
                print(f'{dataset}: 이번 실행의 입력 없음 — 건너뜀')
                continue
            raise FileNotFoundError(f'이번 실행의 연구 입력 없음: {market}')
        payload = json.loads(path.read_text())
        target = ROOT / 'research' / f'{dataset}.json'
        state = json.loads(target.read_text()) if target.exists() else {}
        supplement_prices(payload, state)
        process(payload, state)
        if not state.get('days'):
            print(f'{market}: 정규장 마감 후 첫 기록을 기다립니다.')
            continue
        mark_price_basis(state, market)
        write_json(target, state)
        write_json(ROOT / 'docs' / 'research' / f'{dataset}.json', public_view(state))
        print(f'{market}: {len(state["days"])} daily observations, {len(state["signals"])} signal episodes; {state["latestSession"]}')

if __name__ == '__main__':
    main()
