import unittest
import subprocess
from unittest.mock import patch
from datetime import datetime, timezone
from collection_health import route, latest_closed_session, caught_up, apply_floor, weekday_floor

class CollectionHealthTests(unittest.TestCase):
    def test_source_provenance_uses_checkout_not_delayed_event(self):
        from research_tracker import source_commit
        with patch('research_tracker.subprocess.check_output', return_value='a'*40+'\n'), patch.dict('os.environ', {'GITHUB_SHA':'b'*40}):
            self.assertEqual(source_commit(), 'a'*40)
        with patch('research_tracker.subprocess.check_output', side_effect=subprocess.CalledProcessError(1, 'git')), patch.dict('os.environ', {'GITHUB_SHA':'b'*40}):
            self.assertIsNone(source_commit())
    def test_delayed_us_schedule_catches_kr_without_guessing_calendar(self):
        plan = route('schedule', '7 5 * * 2-6', '', '', {'KR':'2026-10-06','US':'2026-10-05'}, {'KR':'2026-10-02','US':'2026-10-05'})
        self.assertEqual(plan['markets'], ['KR'])
    def test_closed_holiday_and_fresh_backup_skip_unchanged_sessions(self):
        plan=route('schedule','43 11 * * 1-5','','',{'KR':'2026-10-02','US':'2026-10-02'},{'KR':'2026-10-02','US':'2026-10-02'})
        self.assertFalse(plan['needed'])
    def test_source_failure_is_not_a_holiday_and_unknown_cron_is_not_us(self):
        self.assertTrue(route('schedule','7 11 * * 1-5','','',{'KR':None,'US':'2026-10-05'},{'US':'2026-10-05'})['needed'])
        with self.assertRaises(ValueError):route('schedule','wrong','','',{}, {})
    def test_saved_session_ahead_of_lagging_index_is_caught_up(self):
        self.assertTrue(caught_up('2026-10-27', '2026-10-26'))
        self.assertTrue(caught_up('2026-10-26', '2026-10-26'))
        self.assertFalse(caught_up('2026-10-23', '2026-10-26'))
        self.assertFalse(caught_up(None, '2026-10-26'))
        plan = route('schedule', '7 11 * * 1-5', '', '', {'KR': '2026-10-26', 'US': '2026-10-26'}, {'KR': '2026-10-27', 'US': '2026-10-26'})
        self.assertFalse(plan['needed'])
    def test_manual_market_is_preserved(self):
        self.assertEqual(route('workflow_dispatch','','KR','',{}, {})['markets'],['KR'])
        self.assertEqual(route('push','','','fix [run-kr]',{}, {})['markets'],['KR'])
    def test_holiday_restart_and_intraday_exclusion(self):
        stamps=[int(datetime(2026,10,d,tzinfo=timezone.utc).timestamp()) for d in (2,6)]
        payload={'chart':{'result':[{'timestamp':stamps,'indicators':{'quote':[{'close':[100,101]}]}}]}}
        self.assertEqual(latest_closed_session(payload,'KR',datetime(2026,10,6,5,tzinfo=timezone.utc)),'2026-10-02')
        self.assertEqual(latest_closed_session(payload,'KR',datetime(2026,10,6,11,tzinfo=timezone.utc)),'2026-10-06')
        self.assertEqual(latest_closed_session(payload,'US',datetime(2026,10,6,11,tzinfo=timezone.utc)),'2026-10-05')
    def test_lagging_index_is_raised_to_last_closed_weekday(self):
        late = datetime(2026,11,2,20,43,tzinfo=timezone.utc)  # 11/3 05:43 KST
        self.assertEqual(weekday_floor('KR', late), '2026-11-02')
        self.assertEqual(apply_floor('2026-10-30', 'KR', late), '2026-11-02')
        self.assertEqual(apply_floor('2026-11-02', 'KR', late), '2026-11-02')
        self.assertIsNone(apply_floor(None, 'KR', late))
        sat = datetime(2026,10,31,11,tzinfo=timezone.utc)
        self.assertEqual(apply_floor('2026-10-30', 'KR', sat), '2026-10-30')
        self.assertEqual(weekday_floor('US', datetime(2026,11,2,20,53,tzinfo=timezone.utc)), '2026-10-30')

if __name__ == '__main__':unittest.main()

class VerifySessions(unittest.TestCase):
    def test_added_schedules(self):
        for spec, m in [('41 6,7 * * 1-5','KR'),('53 6 * * 1-5','KR'),('23 2,6 * * 2-6','US'),('37 3 * * 2-6','US'),('13 7 * * 2-6','US')]:
            self.assertEqual(route('schedule', spec, '', '', {m:None}, {})['markets'],[m])

    def test_stale_duplicate_and_missing_rejected(self):
        import collection_health as h
        plan=dict(markets=['US'],startedAt='t',expected={'US':'2026-12-18'})
        state=dict(priceAsOf='2026-12-18',status='current',collectionStartedAt='t')
        health=dict(markets=dict(US=state))
        row=dict(code='A',close=5,status='OK')
        with patch.object(h,'read',return_value=[row]):
            h.verify(plan,health)
            state['priceAsOf']='2026-12-17'
            with self.assertRaises(SystemExit): h.verify(plan,health)
        state['priceAsOf']='2026-12-18'
        for rows in ([], [row,row]):
            with patch.object(h,'read',return_value=rows), self.assertRaises(SystemExit):
                h.verify(plan,health)


class RetryLowCoverage(unittest.TestCase):
    """2026-12-09·12-15 미국: 종목 시세가 지수보다 하루 늦어 508종목이 전부 빠졌는데 완료로 처리돼 재수집되지 않았다."""
    EXPECTED = {'KR': '2026-12-15', 'US': '2026-12-15'}

    def payload(self, quote_day, recorded_at, n=10):
        codes = [f'S{i}' for i in range(n)]
        return {'market': 'us', 'strategyId': 's', 'strategySeriesId': 'x', 'strategy': {'config': {}}, 'recordedAt': recorded_at,
                'rows': [{'code': c, 'name': c, 'market': 'US', 'status': 'OK', 'close': 10.0, 'priceAsOf': quote_day,
                          'trendOk': True, 'inUniverse': True} for c in codes],
                'prices': {c: {quote_day: 10.0} for c in codes},
                'benchmarks': {'US': {'2026-12-14': 1.0, '2026-12-15': 1.0}}}

    def plan(self, state):
        from collection_health import covered_session
        return route('schedule', '23 2,6 * * 2-6', '', '', self.EXPECTED, {'KR': '2026-12-15', 'US': covered_session(state)})

    def test_empty_session_is_retried_then_repaired(self):
        import tempfile
        from pathlib import Path
        from research_tracker import process
        with tempfile.TemporaryDirectory() as tmp:
            state = process(self.payload('2026-12-14', '2026-12-16T01:06:00+00:00'), {}, root=Path(tmp))
            self.assertEqual(state['latestSession'], '2026-12-15')
            self.assertEqual(self.plan(state)['markets'], ['US'])
            state = process(self.payload('2026-12-15', '2026-12-16T02:38:00+00:00'), state, root=Path(tmp))
        self.assertFalse(self.plan(state)['needed'])
        self.assertEqual([s['date'] for s in state['signals']], ['2026-12-15'] * 10)

    def test_threshold_and_legacy_records(self):
        from collection_health import covered_session
        def state(seen, rows=10):
            return {'latestSession': 'd', 'days': {'x:d': {'date': 'd', 'rows': rows, 'observedCodes': ['a'] * seen}}}
        self.assertIsNone(covered_session(state(7)))
        self.assertEqual(covered_session(state(8)), 'd')
        self.assertEqual(covered_session({'latestSession': 'd', 'days': {'x:d': {'date': 'd', 'rows': 10}}}), 'd')
        self.assertIsNone(covered_session({}))

    def test_status_reports_low_coverage_as_stale(self):
        import json, tempfile
        from pathlib import Path
        import collection_health as h
        with tempfile.TemporaryDirectory() as tmp, patch.object(h, 'ROOT', Path(tmp)), patch('sys.argv', ['x', 'status']):
            (Path(tmp) / 'output').mkdir()
            research = Path(tmp) / 'docs' / 'research'
            research.mkdir(parents=True)
            (Path(tmp) / 'output' / 'collection_plan.json').write_text(json.dumps(
                {'markets': ['US'], 'startedAt': 't', 'expected': self.EXPECTED}), encoding='utf-8')
            for seen, status in ((0, 'stale'), (10, 'current')):
                (research / 'us.json').write_text(json.dumps({'latestSession': '2026-12-15', 'days': {
                    'x:d': {'date': '2026-12-15', 'rows': 10, 'observedCodes': ['a'] * seen}}}), encoding='utf-8')
                h.main()
                us = json.loads((research / 'collection_status.json').read_text(encoding='utf-8'))['markets']['US']
                self.assertEqual(us['status'], status)
                self.assertEqual('재수집' in us['reason'], status == 'stale')
