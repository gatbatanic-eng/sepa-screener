"""Synthetic controls for scripts/kis_forward.py. No network or credentials."""
import unittest
from scripts.kis_forward import evaluate, simulate


def bar(op, lo, hi, close):
    return dict(open=op, low=lo, high=hi, close=close)


class TestForward(unittest.TestCase):
    def test_execution(self):
        initial = bar(100, 96, 105, 102)
        controls = [
            ([initial], 'expiry', .02),
            ([initial, bar(85, 81, 99, 97)], 'gap_stop', -.15),
            ([initial, bar(112, 89, 114, 95)], 'gap_target', .10),
            ([bar(100, 95, 110, 105)], 'both_stop_first', -.05),
            ([bar(100, 96, 110, 105)], 'target', .10),
            ([bar(100, 94, 101, 99)], 'stop', -.05),
            ([bar(101, 95, 112, 105)], 'skip', None),
            ([bar(95, 90, 110, 100)], 'skip', None),
            ([initial, None], 'missing', None),
            ([bar(100, 103, 110, 105)], 'missing', None),
        ]
        for path, rule, expected in controls:
            with self.subTest(rule=rule):
                result = simulate({'low': 95}, path)
                self.assertEqual(rule, result['rule'])
                if expected is None:
                    self.assertNotIn('rule_gross', result)
                else:
                    self.assertAlmostEqual(expected, result['rule_gross'])

    def test_groups_and_timing(self):
        days = ['20260102', '20260105']
        signal = dict(session=days[0], slot='2030', ranking=['000001', '000002'],
                      research=['000001'], setup=['000001'], confirmedSetup=[],
                      checked=2, outside=3)
        bars = {(days[0], '000001'): bar(96, 95, 100, 97),
                (days[1], '000001'): bar(100, 96, 104, 103),
                (days[1], 'KOSPI'): bar(200, 198, 205, 202)}
        first, absent, five, twenty = list(evaluate(signal, bars, days))
        self.assertTrue(first['partial'] and first['chart_pass'])
        self.assertFalse(first['catalyst_overlap'])
        self.assertAlmostEqual(first['gross'], .03)
        self.assertAlmostEqual(first['excess'], .02)
        self.assertEqual(absent['status'], 'missing')
        self.assertEqual((five['status'], twenty['status']), ('pending', 'pending'))
        for change in [dict(slot='test'), dict(history=[signal]),
                       dict(confirmedSetup=['000002']), dict(ranking=['000001']*2)]:
            with self.assertRaises(ValueError):
                list(evaluate({**signal, **change}, bars, days))
