"""Closed-session routing and auditable collection health; no trading rules."""
import argparse
import json
import math
import os
from datetime import datetime, timezone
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

def weekday_floor(market, now):
    """공휴일을 모르는 대신 '평일 마감 후면 그 평일 자료가 있어야 한다'는 하한. 기준지수가 이보다 뒤처지면 지수 소스 지연으로 본다."""
    zone = ZoneInfo('Asia/Seoul' if market == 'KR' else 'America/New_York')
    local = now.astimezone(zone)
    cutoff = (15, 40) if market == 'KR' else (16, 10)
    day = local.date()
    if (local.hour, local.minute) < cutoff:
        day = day.fromordinal(day.toordinal() - 1)
    while day.weekday() >= 5:
        day = day.fromordinal(day.toordinal() - 1)
    return day.isoformat()

def apply_floor(expected, market, now):
    """지수 소스가 마감된 직전 평일보다 뒤처지면 그 평일을 기준일로 쓴다(Yahoo 지연 시 수집 누락 방지).
    공휴일이면 불필요한 재수집이 생길 뿐 자료는 같다."""
    if not expected:
        return expected
    return max(expected, weekday_floor(market, now))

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
