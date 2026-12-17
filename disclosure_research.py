"""Small, price-independent OpenDART research pilot. No orders or buy signals."""
import argparse
import datetime as dt
import copy
import http.client
import hashlib
import html
import io
import json
import math
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import publish_fundamentals as pf

ROOT = Path(__file__).resolve().parent
PILOT = [('355150', '코스텍시스'), ('007810', '코리아써키트'),
         ('353200', '대덕전자'), ('005930', '삼성전자'), ('010950', 'S-Oil')]
EXTRA = {
    'assets': (['ifrs-full_Assets'], ['자산총계']),
    'inventory': (['ifrs-full_Inventories'], ['재고자산']),
    'receivables': (['ifrs-full_CurrentTradeReceivables', 'ifrs-full_TradeReceivables', 'dart_ShortTermTradeReceivable', 'ifrs-full_TradeAndOtherCurrentReceivables'], ['매출채권', '매출채권및기타채권']),
    'capexYtd': (['ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities', 'ifrs-full_PurchaseOfPropertyPlantAndEquipment'], ['유형자산의취득', '유형자산취득']),
}
PPE_NAMES = ('토지', '건물', '구축물', '기계장치', '차량운반구', '공구와기구', '공구와비품', '비품', '시설장치', '건설중인자산', '기타유형자산')
TERMS = {
    '사업·고객': ['주요 제품', '주요제품', '주요 고객', '주요고객', '매출실적'],
    '수주·증설': ['수주상황', '수주현황', '공급계약', '시설투자', '생산능력'],
    '성장 검증': ['가동률', '신규 고객', '신규고객', '양산', '연구개발'],
    '주주·재무 위험': ['전환사채', '교환사채', '유상증자', '계속기업', '소송', '계약해지'],
}


def valid(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]


class DartRequestError(RuntimeError):
    """Sanitized diagnostics; never expose response bodies, URLs or API keys."""
    def __init__(self, endpoint, kind, attempts, status=None, retryable=False):
        self.endpoint, self.kind, self.attempts = endpoint, kind, attempts
        self.status, self.retryable = status, retryable
        super().__init__(f'{kind} ({endpoint}, attempts={attempts}' +
                         (f', status={status}' if status else '') + ')')

    def fields(self):
        return {'reason': str(self), 'errorType': self.kind, 'endpoint': self.endpoint,
                'attempts': self.attempts, 'retryable': self.retryable,
                **({'providerStatus': self.status} if self.status else {})}


def issue(area, exc, **fields):
    return {'area': area, **(exc.fields() if isinstance(exc, DartRequestError)
                            else {'reason': type(exc).__name__, 'errorType': type(exc).__name__}), **fields}


class Client(pf.Dart):
    """Count every physical request, including retries; isolate pilot from other collectors."""
    def __init__(self, key, budget=350, max_attempts=3, sleeper=time.sleep):
        super().__init__(key)
        if budget < 1 or max_attempts < 1:
            raise ValueError('Positive request budget and attempts required')
        self.calls, self.budget, self.max_attempts = 0, budget, max_attempts
        self.sleep, self.lock = sleeper, threading.Lock()
        self.blocked_status = None

    def _parse(self, endpoint, data, attempt):
        def fail(kind, status=None, retryable=True):
            raise DartRequestError(endpoint, kind, attempt, status, retryable)

        def status_code(obj):
            code = obj.get('status') if isinstance(obj, dict) else None
            return code if isinstance(code, str) and re.fullmatch('[0-9]{3}', code) else None

        if endpoint.endswith('.xml'):
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    if not archive.namelist():
                        fail('empty_zip')
                return data
            except zipfile.BadZipFile:
                code = None
                try:
                    code = status_code(json.loads(data))
                except (ValueError, UnicodeError):
                    try:
                        code = status_code({'status': ET.fromstring(data).findtext('status')})
                    except (ET.ParseError, ValueError):
                        pass
                if code and code != '000':
                    fail('dart_status', code, code in ('800', '900'))
                fail('invalid_zip')
        try:
            obj = json.loads(data)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            fail(type(exc).__name__)
        code = status_code(obj)
        if code is None:
            fail('invalid_response_schema')
        if code == '013':
            return {'list': [], 'total_page': 0} if endpoint == 'list.json' else []
        if code != '000':
            fail('dart_status', code, code in ('800', '900'))
        if endpoint == 'company.json':
            return obj
        rows = obj.get('list')
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            fail('invalid_response_schema')
        if endpoint == 'list.json':
            try:
                if int(obj['total_page']) < 1 or any(not r.get(k) for r in rows for k in ('rcept_no', 'report_nm', 'rcept_dt')):
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                fail('invalid_response_schema')
            return obj
        if endpoint == 'fnlttSinglAcntAll.json' and any(
                not r.get(k) for r in rows for k in ('rcept_no', 'sj_div', 'account_nm')):
            fail('invalid_response_schema')
        return rows

    def request(self, endpoint, **params):
        url = 'https://opendart.fss.or.kr/api/' + endpoint + '?' + urllib.parse.urlencode({'crtfc_key': self.key, **params})
        for attempt in range(1, self.max_attempts + 1):
            with self.lock:
                if self.blocked_status:
                    raise DartRequestError(endpoint, 'provider_circuit_open', attempt - 1, self.blocked_status)
                if self.calls >= self.budget:
                    raise DartRequestError(endpoint, 'request_budget_exhausted', attempt - 1)
                self.calls += 1
            retry_delay = None
            try:
                with urllib.request.urlopen(url, timeout=40) as response:
                    return self._parse(endpoint, response.read(), attempt)
            except DartRequestError as exc:
                error = exc
            except urllib.error.HTTPError as exc:
                code = exc.code
                retry_after = exc.headers.get('Retry-After') if exc.headers else None
                if code == 429:
                    retry_delay = min(int(retry_after), 30) if retry_after and retry_after.isdigit() else 5 * attempt
                exc.close()
                error = DartRequestError(endpoint, 'http_error', attempt, str(code),
                                         code in (408, 429) or 500 <= code <= 599)
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                error = DartRequestError(endpoint, type(exc).__name__, attempt, retryable=True)
            if ((error.kind == 'dart_status' and error.status in ('010', '011', '012', '020')) or
                    (error.kind == 'http_error' and error.status in ('401', '403'))):
                # Subsequent tasks share this run-scoped circuit; already in-flight calls may finish.
                with self.lock:
                    self.blocked_status = error.status
            if not error.retryable or attempt == self.max_attempts:
                raise error from None
            print('DART retry:', str(error), flush=True)
            self.sleep(max(min(2 ** (attempt - 1), 8), retry_delay or 0))


def pick(rows, key):
    ids, names = (pf.ACCOUNTS | EXTRA)[key]
    groups = ['CF'] if key in ('operatingCashFlow', 'capexYtd') else ['BS'] if key in ('cash', 'liabilities', 'equity', 'assets', 'inventory', 'receivables') else ['IS', 'CIS']
    for group in groups:
        subset = [r for r in rows if r.get('sj_div') == group and r.get('currency', 'KRW') == 'KRW']
        if key == 'receivables':
            # Some issuers tag OTHER receivables with the broad trade-and-other ID.
            # Never use that account alone as customer trade receivables.
            subset = [r for r in subset if '매출' in r.get('account_nm', '') or r.get('account_id') in EXTRA['receivables'][0][:3]]
        for ident in ids:
            hits = [r for r in subset if r.get('account_id') == ident]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                return {}  # Ambiguous contexts must not silently receive a value.
        for name in names:
            hits = [r for r in subset if re.sub(r'\s+', '', r.get('account_nm', '')) == name]
            if len(hits) == 1:
                return hits[0]
    if key == 'capexYtd':
        components = [r for r in rows if r.get('sj_div') == 'CF' and r.get('currency', 'KRW') == 'KRW'
                      and re.sub(r'\s+', '', r.get('account_nm', '')) in {n + suffix for n in PPE_NAMES for suffix in ('의취득', '취득')}]
        names = [re.sub(r'\s+', '', r.get('account_nm', '')) for r in components]
        values = [pf.number(r.get('thstrm_amount')) for r in components]
        if components and len(names) == len(set(names)) and all(valid(v) for v in values):
            return {'account_id': 'derived:PPE-components', 'account_nm': '유형자산 취득 세부항목 합계',
                    'thstrm_amount': str(sum(abs(v) for v in values)),
                    'components': [{'accountId': r.get('account_id'), 'accountName': r.get('account_nm'), 'reportedAmount': v} for r, v in zip(components, values)]}
    return {}


def normalize(reports):
    records = []
    for (year, quarter), report in sorted(reports.items()):
        rows, basis = report['rows'], report['basis']
        receipt = rows[0].get('rcept_no', '')
        rec = {'year': year, 'quarter': quarter, 'period': f'{year} Q{quarter}',
               'basis': basis, 'receipt': receipt, 'sourceUrl': 'https://dart.fss.or.kr/dsaf001/main.do?rcpNo=' + receipt,
               'cashFlowBasis': 'standalone-quarter', 'provenance': {}}
        if report.get('observedAt'):
            rec['observedAt'] = report['observedAt']
        if report.get('retained'):
            rec['retained'] = True
        if any(r.get('retained') for r in (report, reports.get((year, quarter - 1), {}), reports.get((year - 1, quarter), {}))):
            rec['usesRetainedData'] = True
        previous = reports.get((year, quarter - 1), {})
        for key in pf.ACCOUNTS | EXTRA:
            row = pick(rows, key)
            value = pf.number(row.get('thstrm_amount'))
            rec['provenance'][key] = {'accountId': row.get('account_id'), 'accountName': row.get('account_nm'), 'receipt': receipt}
            if row.get('components'):
                rec['provenance'][key]['components'] = row['components']
            if key == 'capexYtd':
                rec['provenance'][key]['reportedSignedAmount'] = value
                value = abs(value) if valid(value) else None  # Known purchase outflow, both DART sign conventions.
            if quarter == 4 and key in ('revenue', 'operatingProfit', 'netIncome'):
                ytd = pf.number(pick(previous.get('rows', []), key).get('thstrm_add_amount'))
                value = value - ytd if valid(value) and valid(ytd) and previous.get('basis') == basis else None
                rec['provenance'][key]['subtractReceipt'] = previous.get('rows', [{}])[0].get('rcept_no') if previous.get('rows') else None
            if key in ('operatingCashFlow', 'capexYtd'):
                rec[key + 'Reported'] = value
                if quarter > 1:
                    prior = pf.number(pick(previous.get('rows', []), key).get('thstrm_amount'))
                    if key == 'capexYtd' and valid(prior):
                        prior = abs(prior)
                    value = value - prior if valid(value) and valid(prior) and previous.get('basis') == basis else None
                    rec['provenance'][key]['subtractReceipt'] = previous.get('rows', [{}])[0].get('rcept_no') if previous.get('rows') else None
            rec['capex' if key == 'capexYtd' else key] = value
        sales, profit = rec['revenue'], rec['operatingProfit']
        rec['operatingMargin'] = profit / sales * 100 if valid(sales) and sales > 0 and valid(profit) else None
        rec['fcf'] = rec['operatingCashFlow'] - rec['capex'] if valid(rec['operatingCashFlow']) and valid(rec['capex']) and rec['capex'] >= 0 else None
        records.append(rec)
    for rec in records:
        old = next((q for q in records if q['year'] == rec['year'] - 1 and q['quarter'] == rec['quarter'] and q['basis'] == rec['basis']), {})
        for key in ('revenue', 'operatingProfit', 'inventory', 'receivables'):
            rec[key + 'YoY'] = pf.growth(rec.get(key), old.get(key))
            if key == 'receivables':
                current_name = rec['provenance'][key].get('accountName') or ''
                prior_name = old.get('provenance', {}).get(key, {}).get('accountName') or ''
                if ('기타' in current_name) != ('기타' in prior_name):
                    rec[key + 'YoY'] = {'pct': None, 'label': '채권 범위 불일치'}
    return records


def filings(api, corp, today):
    """Relevant filing families; insider ownership notices are outside this pilot."""
    result = []
    for family in ('A', 'B', 'I', 'F'):
        seen_pages = set()
        declared_total = None
        for page in range(1, 31):
            response = api.request('list.json', corp_code=corp, pblntf_ty=family,
                               bgn_de=(today - dt.timedelta(days=800)).strftime('%Y%m%d'),
                               end_de=today.strftime('%Y%m%d'), last_reprt_at='N',
                               page_count=100, page_no=page, sort='date', sort_mth='desc')
            rows = response.get('list', []) if isinstance(response, dict) else response
            result.extend(rows)
            total_pages = int(response['total_page']) if isinstance(response, dict) and response.get('total_page') is not None else None
            if total_pages is not None:
                if declared_total is None:
                    declared_total = total_pages
                fingerprints = tuple(r['rcept_no'] for r in rows)
                if (page > 1 and (not rows or fingerprints in seen_pages or total_pages != declared_total)):
                    raise DartRequestError('list.json', 'pagination_incomplete', 0)
                seen_pages.add(fingerprints)
                if page >= declared_total:
                    break
            elif len(rows) < 100:
                break
        else:
            raise DartRequestError('list.json', 'pagination_limit_reached', 0)
    return sorted({r['rcept_no']: r for r in result}.values(), key=lambda r: r['rcept_no'], reverse=True)


def report_period(title):
    if not re.search(r'(사업|반기|분기)보고서', title):
        return None
    match = re.search(r'\((\d{4})\.(03|06|09|12)\)', title)
    return (int(match[1]), int(match[2]) // 3) if match else None


def text_from_zip(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = [n for n in archive.namelist() if n.lower().endswith(('.xml', '.html', '.htm'))]
        if sum(archive.getinfo(n).file_size for n in names) > 35_000_000:
            raise RuntimeError('Disclosure document exceeds extraction limit')
        texts = []
        for name in names:
            data = archive.read(name)
            try:
                content = data.decode('utf-8-sig')
            except UnicodeDecodeError:
                content = data.decode('utf-16') if data.startswith((b'\xff\xfe', b'\xfe\xff')) else data.decode('cp949')
            content = re.sub(r'<(script|style)\b[^>]*>.*?</\1>', '', content, flags=re.I | re.S)
            content = re.sub(r'</(?:p|tr|table|title|section|div)>|<br\s*/?>', '\n', content, flags=re.I)
            content = html.unescape(re.sub(r'<[^>]+>', ' ', content))
            texts.append('\n'.join(re.sub(r'\s+', ' ', line).strip() for line in content.splitlines() if line.strip()))
        if not texts:
            raise RuntimeError('No text document in DART archive')
        return '\n'.join(texts)


def evidence(text):
    out = []
    for group, terms in TERMS.items():
        matches = []
        for term in terms:
            for hit in list(re.finditer(re.escape(term), text))[:5]:
                # Keep surrounding context. A keyword hit is not a factual conclusion.
                start, stop = max(0, hit.start() - 180), min(len(text), hit.end() + 420)
                snippet = text[start:stop].strip()
                if snippet not in [m['excerpt'] for m in matches]:
                    matches.append({'term': term, 'offset': hit.start(), 'excerpt': snippet})
        out.append({'topic': group, 'matches': matches[:5], 'status': 'requires_review'})
    return out


def select_documents(rows):
    selected = []
    for kind in ('사업보고서', '반기보고서', '분기보고서'):
        # Compare same fiscal quarter; do not compare Q1 with Q3 or amended with original.
        candidates = [r for r in rows if kind in r.get('report_nm', '') and report_period(r['report_nm'])]
        if not candidates:
            continue
        newest = candidates[0]
        q = report_period(newest['report_nm'])[1]
        same_quarter = [r for r in candidates if report_period(r['report_nm'])[1] == q]
        seen = set()
        for row in same_quarter:
            p = report_period(row['report_nm'])
            if p not in seen:
                selected.append(row)
                seen.add(p)
            if len(seen) >= 2:
                break
    material = [r for r in rows if re.search(r'공급계약|시설투자|전환사채|교환사채|유상증자|계약해지', r.get('report_nm', ''))]
    selected.extend(material[:2])
    return list({r['rcept_no']: r for r in selected}.values())[:8]


def assess(quarters, today):
    out = {'status': 'hold', 'checks': [], 'warnings': [], 'candidateType': '미확인'}
    if not quarters:
        out['warnings'].append('재무제표 없음')
        return out
    latest = quarters[-1]
    out['latestPeriod'] = latest['period']
    last = quarters[-4:]
    periods = [q['year'] * 4 + q['quarter'] for q in last]
    consecutive = len(last) == 4 and all(b - a == 1 for a, b in zip(periods, periods[1:]))
    same_basis = len({q['basis'] for q in last}) == 1
    if not consecutive or not same_basis:
        out['warnings'].append('최근 4분기 연속성 또는 연결·별도 기준 불일치')
    if (today - pf.period_end(latest['year'], latest['quarter'])).days > 150:
        out['warnings'].append('최근 실적 종료일 150일 초과')
    def check(key, label, value, passed):
        out['checks'].append({'key': key, 'label': label, 'value': value, 'passed': passed})
    growth = [q['revenueYoY']['pct'] for q in quarters[-2:]]
    check('sales', '최근 2분기 매출 전년 대비 10% 이상 증가', growth,
          all(x >= 10 for x in growth) if len(growth) == 2 and all(valid(x) for x in growth) else None)
    profits = [q['operatingProfit'] for q in quarters[-2:]]
    check('profits', '최근 2분기 영업흑자', profits, all(v > 0 for v in profits) if len(profits) == 2 and all(valid(v) for v in profits) else None)
    for key, label in [('operatingCashFlow', '최근 4분기 영업현금흐름 양수'), ('fcf', '최근 4분기 설비취득 차감 현금흐름 양수')]:
        values = [q.get(key) for q in last]
        value = sum(values) if consecutive and same_basis and all(valid(v) for v in values) else None
        check(key, label, value, value > 0 if valid(value) else None)
    eq = latest['equity']
    check('equity', '자본총계 양수', eq, eq > 0 if valid(eq) else None)
    for key in ('inventory', 'receivables'):
        g, sales = latest[key + 'YoY']['pct'], latest['revenueYoY']['pct']
        if valid(g) and valid(sales) and g > sales + 20:
            out['warnings'].append(('재고' if key == 'inventory' else '채권') + ' 증가율이 매출 증가율을 20%p 초과: 원문 확인')
    if any(c['passed'] is None for c in out['checks']):
        out['warnings'].append('필수 비교·현금흐름 계정 미확인')
    old = next((q for q in quarters if q['year'] == latest['year'] - 1 and q['quarter'] == latest['quarter'] and q['basis'] == latest['basis']), {})
    a, b = latest['operatingProfit'], old.get('operatingProfit')
    out['candidateType'] = '흑자전환 관찰' if valid(a) and valid(b) and a > 0 > b else '성장 지속 검증'
    out['status'] = 'hold' if out['warnings'] else 'review_candidate' if all(c['passed'] for c in out['checks']) else 'conditions_not_met'
    return out


def prior_report_map(previous):
    return {(r['year'], r['quarter']): {**r, 'observedAt': r.get('observedAt') or previous.get('checkedAt')}
            for r in previous.get('rawReports', [])
            if r.get('basis') in ('CFS', 'OFS') and r.get('rows')}


def retain_report(reports, old_reports, period, issues, problem):
    old = old_reports.get(period)
    if old:
        reports[period] = {**old, 'retained': True}
        problem.update(retained=True, observedAt=old.get('observedAt'))
    else:
        problem['retained'] = False
    issues.append(problem)


def hold(review, message):
    review['status'] = 'hold'
    if message not in review['warnings']:
        review['warnings'].append(message)


def last_complete(previous):
    return previous.get('lastCompleteAt') or (
        previous.get('checkedAt') if previous.get('status') == 'ok' else None)


def collect(api, corp, code, name, now, previous=None):
    previous = previous or {}
    today = now.date()
    issues = []
    filings_retained = False
    try:
        notices = filings(api, corp, today)
        if not notices and previous.get('filings'):
            raise DartRequestError('list.json', 'unexpected_empty_filing_list', 0)
    except Exception as exc:
        notices = [{'rcept_no': f['receipt'], 'report_nm': f['title'], 'rcept_dt': f['filedAt']}
                   for f in previous.get('filings', [])]
        filings_retained = bool(notices)
        issues.append(issue('공시 목록', exc, retained=filings_retained,
                            observedAt=previous.get('filingsObservedAt') or previous.get('checkedAt')))
        print(code, 'filing list unavailable:', issues[-1]['reason'], flush=True)
    expected = {p for r in notices if (p := report_period(r.get('report_nm', '')))}
    old_reports = prior_report_map(previous)
    reports = {}
    # Revisit old periods to detect corrections, even after retaining a prior report.
    for year in range(today.year - 2, today.year + 1):
        for quarter, report_code in pf.REPORTS.items():
            if pf.period_end(year, quarter) >= today:
                continue
            period = (year, quarter)
            area = f'{year} Q{quarter} 재무'
            try:
                rows = api.request('fnlttSinglAcntAll.json', corp_code=corp, bsns_year=year, reprt_code=report_code, fs_div='CFS')
                basis = 'CFS'
                if not rows:
                    rows = api.request('fnlttSinglAcntAll.json', corp_code=corp, bsns_year=year, reprt_code=report_code, fs_div='OFS')
                    basis = 'OFS'
            except Exception as exc:
                retain_report(reports, old_reports, period, issues, issue(area, exc))
                print(code, year, quarter, 'financial request unavailable:', issues[-1]['reason'], flush=True)
                continue
            if not rows and (period in old_reports or period in expected):
                retain_report(reports, old_reports, period, issues,
                              {'area': area, 'reason': '공시 또는 기존 재무자료가 있으나 API 자료 없음(013)',
                               'errorType': 'unexpected_no_data'})
                continue
            if rows and basis == 'OFS' and old_reports.get(period, {}).get('basis') == 'CFS':
                retain_report(reports, old_reports, period, issues,
                              {'area': area, 'reason': '기존 연결자료가 별도자료로 대체될 위험: 기준 확인 필요',
                               'errorType': 'basis_downgrade'})
                continue
            if rows:
                if not any(valid(pf.number(pick(rows, k).get('thstrm_amount'))) for k in ('revenue', 'operatingProfit', 'equity')):
                    retain_report(reports, old_reports, period, issues,
                                  {'area': area, 'reason': '필수 재무계정 확인 불가', 'errorType': 'unusable_financial_rows'})
                    continue
                # An apparently successful but reduced statement must not erase a
                # previously numeric key account. Keep the whole prior report, never mix bases.
                old = old_reports.get(period, {})
                lost = [k for k in ('revenue', 'operatingProfit', 'equity', 'operatingCashFlow', 'capexYtd')
                        if valid(pf.number(pick(old.get('rows', []), k).get('thstrm_amount')))
                        and not valid(pf.number(pick(rows, k).get('thstrm_amount')))]
                if lost:
                    retain_report(reports, old_reports, period, issues,
                                  {'area': area, 'reason': '기존 수치가 있는 주요 계정 누락: ' + ', '.join(lost),
                                   'errorType': 'financial_account_regression'})
                    continue
                reports[period] = {'rows': rows, 'basis': basis, 'observedAt': now.isoformat()}
    quarters = normalize(reports)
    review = assess(quarters, today)
    print(code, 'financial periods:', len(quarters), 'filings:', len(notices), flush=True)
    if expected and (not quarters or max(expected) > (quarters[-1]['year'], quarters[-1]['quarter'])):
        issues.append({'area': '최신 정기공시', 'reason': '최신 정기공시가 재무제표에 미반영',
                       'errorType': 'latest_period_missing'})
    if not quarters:
        issues.append({'area': '재무자료', 'reason': '재무제표 없음', 'errorType': 'no_financials'})
    documents = []
    previous_documents = {d['receipt']: d for d in previous.get('documents', []) if d.get('textDigest')}
    for row in select_documents(notices):
        receipt = row['rcept_no']
        doc = {'receipt': receipt, 'title': row['report_nm'], 'filedAt': row['rcept_dt'],
               'sourceUrl': 'https://dart.fss.or.kr/dsaf001/main.do?rcpNo=' + receipt}
        try:
            text = text_from_zip(api.request('document.xml', rcept_no=receipt))
            doc.update(status='extracted_requires_review', textDigest=digest(text), textLength=len(text),
                       evidence=evidence(text), observedAt=now.isoformat())
        except Exception as exc:
            old = previous_documents.get(receipt)
            problem = issue('공시 원문 ' + receipt, exc, retained=bool(old))
            if old:
                observed = old.get('observedAt') or previous.get('checkedAt')
                doc.update(old, status='retained', observedAt=observed, reason='이번 원문 조회 실패; 이전 동일 접수번호 발췌')
                problem['observedAt'] = observed
            else:
                doc.update(status='unavailable', reason='DART 원문 추출 실패; 제목만으로 내용 판단 금지')
            issues.append(problem)
        documents.append(doc)
    if not documents:
        issues.append({'area': '공시 원문', 'reason': '검토할 공시 원문 없음', 'errorType': 'no_documents'})
    if issues:
        hold(review, '수집 일부 미확인: 누락 또는 보존 자료를 확인하기 전 후보 판단 보류')
    by_kind = {}
    for doc in documents:
        p = report_period(doc['title'])
        if p:
            kind = ('annual' if p[1] == 4 else 'interim') + str(p[1])
            by_kind.setdefault(kind, []).append(doc)
    comparisons = []
    for kind, docs in by_kind.items():
        if len(docs) >= 2 and all(d.get('textDigest') for d in docs[:2]):
            comparisons.append({'kind': kind, 'currentReceipt': docs[0]['receipt'], 'previousReceipt': docs[1]['receipt'],
                                'textChanged': docs[0]['textDigest'] != docs[1]['textDigest'],
                                'usesRetainedData': any(d['status'] == 'retained' for d in docs[:2]),
                                'status': 'requires_review', 'note': '전년 동분기 문서 비교. 수치·서식 변경도 포함하므로 사업 변화로 자동 판정하지 않음'})
    return {'schemaVersion': 1, 'code': code, 'name': name, 'source': 'OpenDART', 'checkedAt': now.isoformat(),
            'status': 'partial' if issues else 'ok',
            'lastCompleteAt': last_complete(previous) if issues else now.isoformat(),
            'filingsObservedAt': (previous.get('filingsObservedAt') or previous.get('checkedAt')) if filings_retained else now.isoformat(),
            'filingsRetained': filings_retained,
            'collectionIssues': issues,
            'filingScope': '정기·주요사항·거래소·외부감사 공시(A/B/I/F). 임원 지분변동 등은 제외',
            'rawReports': [{'year': year, 'quarter': quarter, 'basis': report['basis'],
                            'observedAt': report.get('observedAt'), 'retained': bool(report.get('retained')),
                            'rows': report['rows'] if report.get('retained') else [{k: r[k] for k in ('rcept_no', 'sj_div', 'currency', 'account_id', 'account_nm', 'thstrm_amount', 'thstrm_add_amount') if k in r}
                                     for r in report['rows'] if r.get('sj_div') == 'CF' or any(r == pick(report['rows'], key) for key in pf.ACCOUNTS | EXTRA)]}
                           for (year, quarter), report in sorted(reports.items())],
            'quarters': quarters[-8:], 'assessment': review, 'documents': documents, 'comparisons': comparisons,
            'filings': [{'receipt': r['rcept_no'], 'title': r['report_nm'], 'filedAt': r['rcept_dt'],
                         'sourceUrl': 'https://dart.fss.or.kr/dsaf001/main.do?rcpNo=' + r['rcept_no']} for r in notices],
            'limits': ['연구 후보이며 매수 신호가 아님', '원문 발췌는 키워드 기반이며 기술해자·계약 확정성을 검증한 결론이 아님',
                       '최신 조회 기준 재무자료: 정정 전 시점의 백테스트에 사용 불가', '동일 기준 재작성 전년 비교표와의 최종 대조는 수동 검토 필요',
                       '금융·보험 및 비12월 결산 기업으로 확장하기 전 별도 처리 필요']}


def atomic_save(path, obj):
    """A failed serialization/write cannot truncate existing public evidence."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.' + path.name + '.', delete=False) as f:
            temp = Path(f.name)
            json.dump(obj, f, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if temp and temp.exists():
            temp.unlink()


def failure_payload(previous, code, name, now, problem):
    payload = copy.deepcopy(previous) if previous else {
        'schemaVersion': 1, 'source': 'OpenDART', 'rawReports': [], 'quarters': [],
        'documents': [], 'comparisons': [], 'filings': [], 'limits': [],
        'assessment': assess([], now.date())}
    payload.update(code=code, name=name, status='error', checkedAt=now.isoformat(),
                   lastCompleteAt=last_complete(previous),
                   retainedObservation=bool(previous.get('rawReports') or previous.get('documents') or previous.get('filings')),
                   dataObservedAt=previous.get('dataObservedAt') or previous.get('checkedAt'))
    for r in payload.get('rawReports', []):
        r['observedAt'] = r.get('observedAt') or payload['dataObservedAt']
        r['retained'] = True
    for q in payload.get('quarters', []):
        q['observedAt'] = q.get('observedAt') or payload['dataObservedAt']
        q['usesRetainedData'] = q['retained'] = True
    for d in payload.get('documents', []):
        if d.get('textDigest'):
            d['observedAt'] = d.get('observedAt') or payload['dataObservedAt']
            d['status'] = 'retained'
    if payload.get('filings'):
        payload['filingsRetained'] = True
        payload['filingsObservedAt'] = payload.get('filingsObservedAt') or payload['dataObservedAt']
    payload['collectionIssues'] = [problem]
    hold(payload['assessment'], '이번 수집 실패: 보존 자료는 현재 후보 판단에 사용하지 않음')
    return payload


def financial_content(payload):
    return [{k: v for k, v in q.items() if k not in ('observedAt', 'retained', 'usesRetainedData')}
            for q in payload.get('quarters', [])]


def raw_content(payload):
    return [{k: r[k] for k in ('year', 'quarter', 'basis', 'rows')} for r in payload.get('rawReports', [])]


def save_observation(root, output, payload, previous):
    if previous:
        payload['previousObservationAt'] = previous.get('checkedAt')
        payload['financialDataChanged'] = digest(financial_content(previous)) != digest(financial_content(payload)) or digest(raw_content(previous)) != digest(raw_content(payload))
    payload.pop('snapshot', None)
    snap = root / f"research/disclosures/{payload['code']}/{digest(payload)}.json"
    if not snap.exists():
        atomic_save(snap, payload)
    payload['snapshot'] = snap.relative_to(root).as_posix()
    atomic_save(output / (payload['code'] + '.json'), payload)


def is_fresh_complete(previous, now):
    try:
        age = (now - dt.datetime.fromisoformat(previous['checkedAt'])).total_seconds()
        return previous.get('status') == 'ok' and not previous.get('collectionIssues') and 0 <= age < 86400
    except (KeyError, TypeError, ValueError):
        return False


def run(root, now, *, offline=False, retry_incomplete=False, key='', client_factory=Client, pilot=PILOT):
    output = root / 'docs/data/disclosures'
    results, errors, reused = [], [], set()
    selected, previous = [], {}
    def failed(code, name, problem, *, persist=True):
        payload = failure_payload(previous.get(code, {}), code, name, now, problem)
        if persist:
            save_observation(root, output, payload, previous.get(code, {}))
        results.append(payload)
        errors.append({'code': code, 'name': name, **problem})
        print(code, 'collection failed:', problem['reason'], flush=True)

    for code, name in pilot:
        path = output / (code + '.json')
        try:
            prev = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
            if not isinstance(prev, dict) or (prev and (prev.get('code') != code or not isinstance(prev.get('assessment'), dict))):
                raise ValueError('Invalid prior observation')
        except (OSError, ValueError, TypeError) as exc:
            failed(code, name, issue('기존 자료 읽기', exc), persist=False)
            continue
        previous[code] = prev
        if offline:
            if not prev:
                failed(code, name, {'area': '기존 자료', 'reason': '기존 공시 검증 자료 없음',
                                    'errorType': 'no_previous'}, persist=False)
                continue
            payload = copy.deepcopy(prev)
            if payload.get('rawReports'):
                quarters = normalize(prior_report_map(payload))
                payload['quarters'] = quarters[-8:]
                payload['assessment'] = assess(quarters, now.date())
            if payload.get('status') != 'ok' or payload.get('collectionIssues'):
                hold(payload['assessment'], '기존 수집 누락 미해결')
            results.append(payload)
        elif retry_incomplete and is_fresh_complete(prev, now):
            results.append(prev)
            reused.add(code)
            print(code, 'reuse complete observation:', prev['checkedAt'], flush=True)
        else:
            selected.append((code, name))

    if selected:
        try:
            if not key:
                raise DartRequestError('configuration', 'missing_api_key', 0)
            api = client_factory(key)
            corps = api.corporations()
            if not corps:
                raise DartRequestError('corpCode.xml', 'empty_corporation_map', 0)
        except Exception as exc:
            for code, name in selected:
                failed(code, name, issue('기업 목록/API 초기화', exc))
        else:
            with ThreadPoolExecutor(max_workers=4) as pool:
                jobs = {}
                for code, name in selected:
                    if code not in corps:
                        failed(code, name, {'area': '기업 코드', 'reason': 'DART 기업코드 미확인',
                                            'errorType': 'corporation_not_found'})
                    else:
                        jobs[pool.submit(collect, api, corps[code], code, name, now, previous[code])] = (code, name)
                for job in as_completed(jobs):
                    code, name = jobs[job]
                    try:
                        payload = job.result()
                    except Exception as exc:
                        failed(code, name, issue('기업 수집', exc))
                        continue
                    save_observation(root, output, payload, previous[code])
                    results.append(payload)
                    print(code, payload['status'], payload['assessment']['status'], flush=True)
            print('OpenDART HTTP attempts:', api.calls, flush=True)

    index_rows = []
    for r in sorted(results, key=lambda x: x['code']):
        issues = r.get('collectionIssues', [])
        row = {k: r[k] for k in ('code', 'name', 'checkedAt', 'status', 'assessment')}
        row.update(documentCount=len(r.get('documents', [])), collectionIssues=issues,
                   issueCount=len(issues), lastCompleteAt=last_complete(r),
                   retainedReportCount=sum(bool(x.get('retained')) for x in r.get('rawReports', [])),
                   retainedDocumentCount=sum(x.get('status') == 'retained' for x in r.get('documents', [])),
                   filingsRetained=bool(r.get('filingsRetained')),
                   retainedObservation=bool(r.get('retainedObservation')),
                   reused=r['code'] in reused)
        index_rows.append(row)
    complete = sum(r['status'] == 'ok' for r in results)
    partial = sum(r['status'] == 'partial' for r in results)
    failed_count = sum(r['status'] == 'error' for r in results)
    index = {'schemaVersion': 1, 'checkedAt': now.isoformat(), 'mode': 'offline' if offline else 'live',
             'status': 'ok' if complete == len(pilot) else 'partial' if complete or partial else 'error',
             'requested': len(pilot), 'received': complete + partial, 'complete': complete,
             'partial': partial, 'failed': failed_count, 'reused': len(reused),
             'issueCount': sum(r['issueCount'] for r in index_rows), 'errors': errors, 'rows': index_rows}
    atomic_save(output / 'index.json', index)
    return index


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--offline', action='store_true', help='Rebuild assessment from existing pilot files without API calls')
    parser.add_argument('--retry-incomplete', action='store_true', help='Reuse complete observations less than one day old and retry missing companies')
    args = parser.parse_args()
    index = run(ROOT, dt.datetime.now(dt.timezone.utc), offline=args.offline,
                retry_incomplete=args.retry_incomplete, key=os.environ.get('DART_API_KEY', '').strip())
    # Existing workflow preserves evidence before reporting failure.
    if not args.offline and index['status'] != 'ok':
        raise RuntimeError('Disclosure coverage incomplete; inspect public index')


if __name__ == '__main__':
    main()
