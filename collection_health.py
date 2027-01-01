"""Closed-session routing and auditable collection health; no trading rules."""
import argparse
import json
import math
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
MIN_COVERAGE = .8  # 이 비율 미만으로 수집된 거래일은 완료로 치지 않고 다음 예약에서 다시 수집
SCHEDULES = {'7 11 * * 1-5': 'KR', '43 11 * * 1-5': 'KR', '39 12 * * 1-5': 'KR', '7 5 * * 2-6': 'US', '43 5 * * 2-6': 'US'}
SCHEDULES.update({'41 6,7 * * 1-5':'KR','53 6 * * 1-5':'KR',
                  '23 2,6 * * 2-6':'US','37 3 * * 2-6':'US','13 7 * * 2-6':'US'})
PLAN_LABELS = {'KR': '평일 15:41 목표 · 보완 15:53/16:41/20:07/20:43/21:39 KST', 'US': '화~토 11:23 목표 · 보완 12:37/14:07/14:43/15:23/16:13 KST'}

def latest_closed_session(payload, market, now):
    zone = ZoneInfo('Asia/Seoul' if market == 'KR' else 'America/New_York')
    local = now.astimezone(zone)
    cutoff = (15, 40) if market == 'KR' else (16, 10)
    result = payload.get('chart', {}).get('result') or []
    if not result:
        raise ValueError('기준지수 응답 없음')
    row = result[0]
    closes = row.get('indicators', {}).get('quote', [{}])[0].get('close', [])
    days = []
    for stamp, close in zip(row.get('timestamp', []), closes):
        if not isinstance(close, (float, int)) or isinstance(close, bool) or not math.isfinite(close) or close <= 0:
            continue
        day = datetime.fromtimestamp(stamp, zone).date()
        if day < local.date() or day == local.date() and (local.hour, local.minute) >= cutoff:
            days.append(day.isoformat())
    if not days:
        raise ValueError('완결 지수 일봉 없음')
    return max(days)

@lru_cache(maxsize=None)
def exchange_sessions(market):
    """거래소 달력의 거래일과 마지막 날짜. 라이브러리가 없거나 고장 나면 None(평일 기준으로 되돌아감)."""
    try:
        import exchange_calendars
        days = exchange_calendars.get_calendar('XKRX' if market == 'KR' else 'XNYS', start='2026-01-01').sessions
        return frozenset(d.date() for d in days), days[0].date(), days[-1].date()
    except Exception as exc:
        print('::warning::거래소 달력을 쓸 수 없어 평일 기준으로 판단:', market, type(exc).__name__)
        return None

def kr_bars_closed(day, flow):
    """달력에 없는 한국 휴장(임시공휴일 등). NHPLUG 개장일 목록을 그날 장 마감(07:00 UTC) 뒤에 확인했는데 그날이 없으면 휴장이다(agents/freshness.py와 같은 기준)."""
    try:
        bars = {datetime.strptime(str(b), '%Y%m%d').date() for b in flow.get('krBars') or []}
        checked = datetime.fromisoformat(str(flow.get('generatedAt')))
    except (AttributeError, TypeError, ValueError):
        return False
    if not bars or checked.tzinfo is None or day < min(bars):
        return False
    return day not in bars and checked >= datetime(day.year, day.month, day.day, 7, tzinfo=timezone.utc)

def is_session(market, day):
    """거래소가 열린 날인가. 달력 범위 밖이거나 달력을 못 쓰면 평일을 거래일로 본다."""
    if day.weekday() >= 5:
        return False
    known = exchange_sessions(market)
    if known and known[1] <= day <= known[2] and day not in known[0]:
        return False
    return not (market == 'KR' and kr_bars_closed(day, read(ROOT / 'research' / 'nhplug' / 'kr_flow.json')))

def session_floor(market, now):
    """마감 시각이 지난 마지막 거래일. 이날 자료는 있어야 하며, 기준지수가 이보다 뒤처지면 지수 소스 지연으로 본다."""
    zone = ZoneInfo('Asia/Seoul' if market == 'KR' else 'America/New_York')
    local = now.astimezone(zone)
    cutoff = (15, 40) if market == 'KR' else (16, 10)
    day = local.date()
    if (local.hour, local.minute) < cutoff:
        day -= timedelta(days=1)
    while not is_session(market, day):
        day -= timedelta(days=1)
    return day.isoformat()

def apply_floor(expected, market, now):
    """지수 소스가 마감된 마지막 거래일보다 뒤처지면 그 거래일을 기준일로 쓴다(Yahoo 지연 시 수집 누락 방지).
    휴장일에는 직전 거래일이 기준이라 자료가 이미 있으면 다시 수집하지 않는다(2026-12-25·12-31에는 휴장일 자료를 기다리다 실패했다)."""
    if not expected:
        return expected
    return max(expected, session_floor(market, now))

def probe(market, now):
    symbol = '%5EKS11' if market == 'KR' else '%5EGSPC'
    url = 'https://query1.finance.yahoo.com/v8/finance/chart/' + symbol + '?range=1mo&interval=1d'
    with urlopen(Request(url, headers={'User-Agent': 'GoldenCode-CollectionHealth/1.0'}), timeout=15) as response:
        return latest_closed_session(json.load(response), market, now)

def read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}

def caught_up(observed, expected):
    """저장된 거래일이 기준 지수 완결일 이상이면 반영 완료. 기준 지수(Yahoo)가 종목 시세보다 늦게 확정돼 expected가 뒤처질 수 있다."""
    return bool(observed and expected and observed >= expected)

def session_coverage(research):
    """마지막 거래일에 실제로 관측된 종목 비율. 관측 목록이 없는 옛 기록은 None(판단하지 않음)."""
    latest = research.get('latestSession')
    ratios = [len(d['observedCodes']) / d['rows'] for d in (research.get('days') or {}).values()
              if d.get('date') == latest and d.get('rows') and isinstance(d.get('observedCodes'), list)]
    return max(ratios, default=None)

def covered_session(research):
    """수집 완료로 인정할 마지막 거래일. 날짜만 찍히고 종목이 비어 있으면(시세 기준일 불일치 등) None -> 재수집 대상."""
    coverage = session_coverage(research)
    return None if coverage is not None and coverage < MIN_COVERAGE else research.get('latestSession')

def route(event, schedule, requested, message, expected, saved):
    if event == 'schedule':
        if schedule not in SCHEDULES:
            raise ValueError('등록되지 않은 예약식: 시장을 임의 선택하지 않음')
        primary = SCHEDULES[schedule]
        markets = [m for m in ('KR', 'US') if expected.get(m) and not caught_up(saved.get(m), expected[m])]
        if expected.get(primary) is None and primary not in markets:
            markets.append(primary)  # unavailable source is not an exchange holiday
    else:
        primary = ('KR' if '[run-kr]' in message else 'ALL' if '[run-all]' in message else 'US') if event == 'push' else requested
        if primary not in ('KR', 'US', 'ALL'):
            raise ValueError('실행 시장 확인 필요')
        markets = ['KR', 'US'] if primary == 'ALL' else [primary]
    return {'market': 'ALL' if len(markets) == 2 else markets[0] if markets else 'NONE', 'needed': bool(markets), 'markets': markets}

def verify(plan, health, root=ROOT):
    if not plan or not isinstance(plan.get('markets'), list) or not health.get('markets'):
        raise ValueError('Missing plan or health report')
    failed = []
    for market in plan['markets']:
        state = health['markets'][market]
        rows = read(root / 'docs' / 'data' / ('latest_' + market.lower() + '.json'))
        valid = [x for x in rows if x.get('status') == 'OK' and (x.get('close') or 0) > 0] if isinstance(rows, list) else []
        session = state.get('priceAsOf')
        expected = plan['expected'].get(market)
        print('CHECK', market, session, expected, len(valid), '/', len(rows))
        if (not valid or len(valid) < MIN_COVERAGE * len(rows) or
                len(set(x['code'] for x in rows)) != len(rows) or
                not expected or session != expected or state['status'] != 'current' or
                state.get('collectionStartedAt') != plan.get('startedAt')):
            failed.append(market)
    if failed:
        raise SystemExit('::error::Check market calendar, session or coverage: ' + ','.join(failed))

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['plan', 'status', 'verify'])
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    at = now.isoformat()
    plan_path = ROOT / 'output' / 'collection_plan.json'
    if args.mode == 'plan':
        expected, errors = {}, {}
        for m in ('KR', 'US'):
            try:
                expected[m] = apply_floor(probe(m, now), m, now)
            except Exception as exc:
                expected[m] = None
                errors[m] = type(exc).__name__ + ': 기준지수 완결일 확인 실패'
        saved = {m: covered_session(read(ROOT / 'docs' / 'research' / (m.lower()+'.json'))) for m in ('KR', 'US')}
        plan = {**route(os.getenv('COLLECTION_EVENT', 'workflow_dispatch'), os.getenv('COLLECTION_SCHEDULE', ''), os.getenv('COLLECTION_MARKET', 'ALL'), os.getenv('COLLECTION_PUSH_MESSAGE', ''), expected, saved), 'startedAt': at, 'expected': expected, 'probeErrors': errors}
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding='utf-8')
        output = os.getenv('GITHUB_OUTPUT')
        if output:
            with open(output, 'a', encoding='utf-8') as handle:
                handle.write('market='+plan['market']+'\nneeded='+str(plan['needed']).lower()+'\n')
        print(json.dumps(plan, ensure_ascii=False))
        return
    plan = read(plan_path)
    path = ROOT / 'docs' / 'research' / 'collection_status.json'
    health = read(path)
    if args.mode == 'verify':
        return verify(plan, health)
    health.update(schemaVersion=1, updatedAt=at, scheduleNotes='목표 시각이며 GitHub Actions 지연 가능. 한국/미국 실제 완결 지수일로 밀린 시장도 보완.', runId=os.getenv('GITHUB_RUN_ID'), markets=health.get('markets', {}))
    for m in ('KR', 'US'):
        previous = health['markets'].get(m, {})
        research = read(ROOT / 'docs' / 'research' / (m.lower()+'.json'))
        expected = plan.get('expected', {}).get(m)
        observed = research.get('latestSession')
        state = 'unverified' if expected is None else 'current' if caught_up(covered_session(research), expected) else 'pending' if m not in plan.get('markets', []) else 'stale'
        attempted = m in plan.get('markets', [])
        health['markets'][m] = {'status': state, 'expectedSession': expected, 'priceAsOf': observed, 'collectionStartedAt': plan.get('startedAt') if attempted else previous.get('collectionStartedAt'), 'checkedAt': at, 'researchUpdatedAt': research.get('updatedAt'), 'runId': os.getenv('GITHUB_RUN_ID') if attempted else previous.get('runId'), 'checkRunId': os.getenv('GITHUB_RUN_ID'), 'attempted': attempted, 'scheduleLabel': PLAN_LABELS[m], 'reason': plan.get('probeErrors', {}).get(m) or ('기준지수와 연구 기록 날짜 일치' if state == 'current' else '종목 수집률 부족 · 다음 예약에서 재수집' if caught_up(observed, expected) else '새 거래일 기록 미반영 · 마지막 정상 자료 보존')}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(health, ensure_ascii=False, indent=2), encoding='utf-8')
    if any(health['markets'][m]['status'] != 'current' for m in plan.get('markets', [])):
        print('::warning::수집 실행 완료와 최신 거래일 반영은 별개입니다. collection_status 확인 필요')

if __name__ == '__main__':
    main()
