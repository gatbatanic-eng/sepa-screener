import copy
import tempfile
import unittest
from pathlib import Path
from research_tracker import align_latest_rows, digest, outcome, process, session_closed, strategy_series_id

DATES = ['2026-09-01','2026-09-02','2026-09-03','2026-09-04','2026-09-07','2026-09-08']
class PriceBasisTests(unittest.TestCase):
    def state(self):
        done = lambda d: {'status': 'complete', 'targetDate': d, 'excessPct': 1.0}
        return {'days': {'a': {'date': '2026-12-21'}, 'b': {'date': '2026-12-22'}, 'c': {'date': '2026-09-11'}},
                'signals': [{'date': '2026-12-14', 'outcomes': {'5': done('2026-12-21'), '20': {'status': 'pending'}}},
                            {'date': '2026-12-15', 'outcomes': {'5': done('2026-12-22')}}]}

    def test_marks_basis_without_changing_values(self):
        from research_tracker import mark_price_basis
        s = mark_price_basis(self.state(), 'kr')
        self.assertEqual([d.get('priceBasis') for d in s['days'].values()], ['after-market', 'regular', None])
        self.assertEqual(s['signals'][0]['outcomes'], {'5': {'status': 'complete', 'targetDate': '2026-12-21', 'excessPct': 1.0, 'priceBasis': 'after-market'}, '20': {'status': 'pending'}})
        self.assertEqual(s['signals'][1]['outcomes']['5']['priceBasis'], 'regular')
        self.assertEqual(mark_price_basis(copy.deepcopy(s), 'kr'), s)
        self.assertEqual(mark_price_basis(self.state(), 'us'), self.state())


class ResearchTests(unittest.TestCase):
    def test_stale_quotes_cannot_be_live_signals_and_same_day_repair_is_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            strategy = {'config': {'version': 1}}
            payload = {'market': 'us', 'strategyId': digest(strategy), 'strategy': strategy,
                       'strategySeriesId': strategy_series_id(strategy),
                       'recordedAt': '2026-09-03T00:00:00+00:00',
                       'rows': [{'code': 'X', 'name': 'X', 'market': 'US', 'status': 'OK',
                                 'inUniverse': True, 'aggressiveGo': True, 'close': 100,
                                 'priceAsOf': DATES[0]}],
                       'prices': {'X': {DATES[0]: 100}}, 'benchmarks': {'US': {DATES[1]: 100}},
                       'groups': ['AGGR_GO'], 'horizons': [1, 5]}
            state = {}; root = Path(tmp)
            process(payload, state, root)
            self.assertEqual(state['latestRows'][0]['dataFreshness'], 'STALE')
            self.assertIsNone(state['latestRows'][0]['aggressiveGo'])
            self.assertEqual(state['signals'], [])
            payload['rows'][0]['priceAsOf'] = DATES[1]
            payload['prices']['X'][DATES[1]] = 100
            process(payload, state, root)
            process(payload, state, root)
            self.assertEqual(len(state['signals']), 1)
            self.assertEqual(state['signals'][0]['date'], DATES[1])
            self.assertEqual(state['latestRows'][0]['dataFreshness'], 'CURRENT')
            payload['rows'][0]['aggressiveGo'] = False
            process(payload, state, root)
            self.assertTrue(next(iter(state['membership'].values())))

    def test_missing_and_ahead_quotes_are_quarantined_without_mutation(self):
        rows = [{'code': 'X', 'market': 'US', 'status': 'OK', 'aggressiveGo': True,
                 'priceAsOf': d} for d in [None, DATES[2], DATES[1]]]
        aligned = align_latest_rows(rows, {'US': DATES[1]}, 'us')
        self.assertEqual([r['dataFreshness'] for r in aligned], ['MISSING', 'AHEAD', 'CURRENT'])
        self.assertEqual(aligned[-1]['status'], 'OK')
        self.assertTrue(rows[0]['aggressiveGo'])

    def test_no_intraday_observation(self):
        self.assertFalse(session_closed("2026-09-14", "2026-09-14T03:00:00+00:00", "kr"))
        self.assertTrue(session_closed("2026-09-14", "2026-09-14T11:00:00+00:00", "kr"))
        self.assertTrue(session_closed("2026-09-11", "2026-09-11T22:00:00+00:00", "us"))
    def test_exchange_horizon_and_no_signal_day_excursion(self):
        s={'date':DATES[0],'originalClose':100}
        b=dict.fromkeys(DATES,100)
        p=dict(zip(DATES,[100,102,103,104,105,110]))
        r=outcome(s,p,b,5)
        self.assertEqual(r['targetDate'],DATES[-1])
        self.assertAlmostEqual(r['returnPct'],10)
        self.assertEqual(r['maxDownPct'],0)
        self.assertEqual(outcome(s,p,b,20)['status'],'pending')
        del p[DATES[-1]]
        self.assertEqual(outcome(s,p,b,5)['status'],'unavailable')
    def test_missing_path_and_split_consistency(self):
        s={'date':DATES[0],'originalClose':100}
        p=dict(zip(DATES,[50,51,52,53,54,55]));b=dict.fromkeys(DATES,100)
        del p[DATES[1]]
        r=outcome(s,p,b,5)
        self.assertAlmostEqual(r['returnPct'],10)
        self.assertTrue(r['baselineRevised'])
        self.assertIsNone(r['maxUpPct'])
    def test_daily_idempotence_revision_unknown_and_new_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            p={'market':'us','strategyId':'a','strategy':{'config':{'rs':80},'source':{'screening.py':'a'}},'recordedAt':'2026-09-09T00:00:00+00:00',
               'rows':[{'code':'X','name':'X','market':'US','status':'OK','inUniverse':True,
                        'trendOk':True,'setupReady':False,'entryState':'WAIT','close':100,'priceAsOf':DATES[0]}],
               'prices':{'X':{DATES[0]:100}},'benchmarks':{'US':{DATES[0]:100}}}
            p['strategySeriesId']=strategy_series_id(p['strategy'])
            state={};root=Path(tmp)
            process(p,state,root);process(p,state,root)
            self.assertEqual(len(state['signals']),1)
            self.assertEqual(len(list(root.rglob('*.gz'))),1)
            p['rows'][0]['close']=101
            process(p,state,root)
            self.assertEqual(len(list(root.rglob('*.gz'))),2)
            self.assertEqual(len(state['days']),1)
            for i,flag,status in [(1,True,'OK'),(2,False,'UNKNOWN'),(3,True,'OK'),(4,False,'OK'),(5,True,'OK')]:
                day=DATES[i];p['benchmarks']['US'][day]=100;p['prices']['X'][day]=100
                p['rows'][0].update(priceAsOf=day,trendOk=flag,status=status)
                process(p,state,root)
            self.assertEqual(len(state['signals']),2)
            # Source-only implementation change stays in the same research series.
            p['strategyId']='b';p['strategy']={'config':{'rs':80},'source':{'screening.py':'b'}}
            p['strategySeriesId']=strategy_series_id(p['strategy'])
            process(p,state,root)
            self.assertEqual(len(state['signals']),2)
            # A numerical strategy change intentionally starts a new series.
            p['strategyId']='c';p['strategy']={'config':{'rs':90},'source':{'screening.py':'b'}}
            p['strategySeriesId']=strategy_series_id(p['strategy'])
            process(p,state,root)
            self.assertEqual(len(state['signals']),3)

    def test_wrong_inherited_series_is_migrated_and_deduplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            strategy={'name':'박스권 하단 반등','config':{'version':1},'sourceHash':'old'}
            sid=digest(strategy)
            signal={'code':'X','name':'X','group':'RANGE_WATCH','date':DATES[0],
                    'benchmark':'US','strategyId':sid,'originalClose':100,'snapshot':'snap',
                    'attributes':{},'outcomes':{'1':{'status':'pending','observedSessions':0}}}
            state={
                'strategies':{sid:{**strategy,'seriesId':'parent-new'}},
                'days':{
                    f'parent-old:{DATES[0]}':{'date':DATES[0],'strategyId':sid,'strategySeriesId':'parent-old','rows':500,'recordedAt':'2026-09-02T00:00:00+00:00','snapshot':'snap','sessions':{'US':DATES[0]}},
                    f'parent-new:{DATES[0]}':{'date':DATES[0],'strategyId':sid,'strategySeriesId':'parent-new','rows':510,'recordedAt':'2026-09-03T00:00:00+00:00','snapshot':'snap2','sessions':{'US':DATES[0]}},
                },
                'signals':[
                    {**copy.deepcopy(signal),'id':'old-1','strategySeriesId':'parent-old'},
                    {**copy.deepcopy(signal),'id':'old-2','strategySeriesId':'parent-new'},
                ],
                'membership':{
                    'parent-old:X:RANGE_WATCH':False,
                    'parent-new:X:RANGE_WATCH':True,
                },
                'latestSession':DATES[0],
            }
            corrected=strategy_series_id(strategy)
            payload={'market':'us','strategyId':sid,'strategy':strategy,'strategySeriesId':corrected,
                     'recordedAt':'2026-09-09T00:00:00+00:00','rows':[],
                     'prices':{'X':{DATES[0]:100,DATES[1]:101}},
                     'benchmarks':{'US':{DATES[0]:100,DATES[1]:100}},
                     'groups':['RANGE_WATCH','RANGE_GO'],'horizons':[1,3,5,10,20,60]}
            process(payload,state,Path(tmp))
            self.assertEqual(len(state['signals']),1)
            self.assertEqual(state['signals'][0]['strategySeriesId'],corrected)
            self.assertEqual(len([d for d in state['days'].values() if d['date']==DATES[0]]),1)
            self.assertTrue(state['membership'][f'{corrected}:X:RANGE_WATCH'])
            self.assertFalse(any(k.startswith('parent-') for k in state['membership']))
if __name__=='__main__': unittest.main()
