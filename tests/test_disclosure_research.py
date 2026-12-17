import datetime as dt
import io
import json
import tempfile
from pathlib import Path
from unittest import mock
import unittest
import zipfile

import disclosure_research as dr


def rows(sales, profit, cfo, capex, receipt, ytd=None):
    accounts = [('IS', 'ifrs-full_Revenue', '매출액', sales),
                ('IS', 'dart_OperatingIncomeLoss', '영업이익', profit),
                ('IS', 'ifrs-full_ProfitLoss', '당기순이익', profit),
                ('CF', 'ifrs-full_CashFlowsFromUsedInOperatingActivities', '영업활동현금흐름', cfo),
                ('CF', 'ifrs-full_PurchaseOfPropertyPlantAndEquipment', '유형자산의취득', capex),
                ('BS', 'ifrs-full_Equity', '자본총계', 100),
                ('BS', 'ifrs-full_Liabilities', '부채총계', 50)]
    return [{'sj_div': sj, 'account_id': aid, 'account_nm': name,
             'thstrm_amount': str(value), 'thstrm_add_amount': str(ytd if aid == 'ifrs-full_Revenue' and ytd is not None else value),
             'currency': 'KRW', 'rcept_no': receipt} for sj, aid, name, value in accounts]


class QuarterTests(unittest.TestCase):
    def test_cash_flow_ytd_is_differenced_not_summed(self):
        reports = {(2026, 1): {'rows': rows(100, 10, 20, 5, '20260515000001'), 'basis': 'OFS'},
                   (2026, 2): {'rows': rows(120, 12, 55, 13, '20260814000001', 220), 'basis': 'OFS'}}
        q = dr.normalize(reports)[-1]
        self.assertEqual(q['revenue'], 120)  # Q2 IS is already standalone, not YTD.
        self.assertEqual(q['operatingCashFlow'], 35)
        self.assertEqual(q['capex'], 8)
        self.assertEqual(q['fcf'], 27)

    def test_q4_income_uses_nine_month_ytd(self):
        reports = {(2025, 3): {'rows': rows(70, 7, 40, 10, '20251114000001', 200), 'basis': 'CFS'},
                   (2025, 4): {'rows': rows(300, 30, 70, 17, '20260318000001'), 'basis': 'CFS'}}
        q = dr.normalize(reports)[-1]
        self.assertEqual(q['revenue'], 100)
        self.assertEqual(q['operatingCashFlow'], 30)
        self.assertEqual(q['capex'], 7)
        self.assertEqual(q['provenance']['revenue']['subtractReceipt'], '20251114000001')

    def test_missing_prior_or_changed_basis_does_not_become_zero(self):
        first = {'rows': rows(100, 10, 50, 5, '20260814000001'), 'basis': 'CFS'}
        self.assertIsNone(dr.normalize({(2026, 2): first})[0]['operatingCashFlow'])
        prior = {'rows': rows(90, 9, 20, 2, '20260515000001'), 'basis': 'OFS'}
        self.assertIsNone(dr.normalize({(2026, 1): prior, (2026, 2): first})[-1]['operatingCashFlow'])

    def test_prefers_income_statement_to_comprehensive_duplicate(self):
        data = rows(100, 10, 20, 5, '20260515000001')
        duplicate = {**data[2], 'sj_div': 'CIS'}
        self.assertEqual(dr.pick(data + [duplicate], 'netIncome')['sj_div'], 'IS')
        self.assertEqual(dr.pick(data + [data[2]], 'netIncome'), {})

    def test_purchase_sign_conventions_have_same_cash_outflow(self):
        data = rows(100, 10, 20, -5, '20260515000001')
        q = dr.normalize({(2026, 1): {'rows': data, 'basis': 'CFS'}})[0]
        self.assertEqual(q['capex'], 5)
        self.assertEqual(q['fcf'], 15)

    def test_component_ppe_is_summed_only_without_aggregate(self):
        data = rows(100, 10, 20, 5, '20260515000001')
        data = [r for r in data if r['account_id'] != 'ifrs-full_PurchaseOfPropertyPlantAndEquipment']
        data.extend({'sj_div': 'CF', 'account_nm': name, 'thstrm_amount': value} for name, value in [('건물의 취득', '2'), ('기계장치의 취득', '3')])
        q = dr.normalize({(2026, 1): {'rows': data, 'basis': 'OFS'}})[0]
        self.assertEqual(q['capex'], 5)
        self.assertEqual(len(q['provenance']['capexYtd']['components']), 2)
        data.append({'sj_div': 'CF', 'account_id': 'ifrs-full_PurchaseOfPropertyPlantAndEquipment', 'thstrm_amount': '5'})
        self.assertEqual(dr.pick(data, 'capexYtd')['thstrm_amount'], '5')

    def test_other_receivable_cannot_replace_customer_receivable(self):
        data = [{'sj_div': 'BS', 'account_id': 'ifrs-full_TradeAndOtherCurrentReceivables', 'account_nm': '기타유동수취채권', 'thstrm_amount': '2'},
                {'sj_div': 'BS', 'account_id': 'dart_ShortTermTradeReceivable', 'account_nm': '매출채권', 'thstrm_amount': '100'}]
        self.assertEqual(dr.pick(data, 'receivables')['thstrm_amount'], '100')
        self.assertEqual(dr.pick(data[:1], 'receivables'), {})


class EvidenceTests(unittest.TestCase):
    def test_extracts_primary_archive_and_marks_excerpt_unreviewed(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as archive:
            archive.writestr('report.xml', '<DOCUMENT><TITLE>수주현황</TITLE><P>양산 일정 지연, 공급계약은 취소 가능.</P></DOCUMENT>')
        text = dr.text_from_zip(buf.getvalue())
        self.assertIn('취소 가능', text)
        evidence = dr.evidence(text)
        self.assertTrue(all(x['status'] == 'requires_review' for x in evidence))
        self.assertIn('취소 가능', evidence[1]['matches'][0]['excerpt'])

    def test_corrected_filing_selected_once_and_same_quarter_compared(self):
        titles = ['[기재정정]분기보고서 (2026.09)', '분기보고서 (2026.09)',
                  '분기보고서 (2026.03)', '분기보고서 (2025.09)']
        notices = [{'rcept_no': str(10-i), 'report_nm': title} for i, title in enumerate(titles)]
        self.assertEqual([x['report_nm'] for x in dr.select_documents(notices)], [titles[0], titles[3]])

    def test_pagination_fetches_every_page(self):
        class API:
            def request(self, endpoint, **params):
                return [{'rcept_no': str(i), 'report_nm': '공시'} for i in range(100)] if params['page_no'] == 1 else [{'rcept_no': '101', 'report_nm': '공시'}]
        self.assertEqual(len(dr.filings(API(), 'corp', dt.date(2026, 10, 29))), 101)

    def test_full_last_page_stops_at_declared_total(self):
        class API:
            def request(self, endpoint, **params):
                if params['page_no'] > 2:
                    raise AssertionError('Must not request beyond declared last page')
                start = (params['page_no'] - 1) * 100
                return {'total_page': 2, 'list': [{'rcept_no': str(i), 'report_nm': '공시'} for i in range(start, start + 100)]}
        self.assertEqual(len(dr.filings(API(), 'corp', dt.date(2026, 10, 29))), 200)

    def test_missing_financials_cannot_pass(self):
        result = dr.assess([], dt.date(2026, 10, 29))
        self.assertEqual(result['status'], 'hold')


class AssessmentTests(unittest.TestCase):
    def quarters(self):
        reports = {}
        for year, limit in ((2024, 4), (2025, 4), (2026, 2)):
            for quarter in range(1, limit + 1):
                sales = 100 * (1.2 ** (year - 2024))
                data = rows(sales * (4 if quarter == 4 else 1), 10 * (4 if quarter == 4 else 1),
                            quarter * 20, quarter * 5, f'{year+1}0101000001', sales * quarter)
                if quarter == 3:
                    data[1]['thstrm_add_amount'] = '30'
                    data[2]['thstrm_add_amount'] = '30'
                reports[(year, quarter)] = {'rows': data, 'basis': 'CFS'}
        return dr.normalize(reports)

    def test_complete_cash_generating_growth_becomes_reading_candidate(self):
        result = dr.assess(self.quarters(), dt.date(2026, 10, 29))
        self.assertEqual(result['status'], 'review_candidate')

    def test_missing_cashflow_blocks_positive_growth(self):
        data = self.quarters()
        data[-1]['operatingCashFlow'] = None
        self.assertEqual(dr.assess(data, dt.date(2026, 10, 29))['status'], 'hold')

    def test_gap_or_mixed_basis_blocks_candidate(self):
        data = self.quarters()
        self.assertEqual(dr.assess(data[:-2] + data[-1:], dt.date(2026, 10, 29))['status'], 'hold')
        data[-1]['basis'] = 'OFS'
        self.assertEqual(dr.assess(data, dt.date(2026, 10, 29))['status'], 'hold')

    def test_stale_financial_period_blocks_candidate(self):
        self.assertEqual(dr.assess(self.quarters(), dt.date(2027, 1, 1))['status'], 'hold')


class RetryTests(unittest.TestCase):
    endpoint = 'fnlttSinglAcntAll.json'
    ok = json.dumps({'status': '000', 'list': rows(100, 10, 20, 5, '20260515000001')}).encode()

    def request(self, bodies, budget=350, endpoint=None):
        client = dr.Client('PRIVATE_TEST_KEY', budget=budget, sleeper=lambda _: None)
        with mock.patch.object(dr.urllib.request, 'urlopen', side_effect=[
                x if isinstance(x, Exception) else io.BytesIO(x) for x in bodies]) as urlopen:
            return client.request(endpoint or self.endpoint), client.calls, urlopen.call_count

    def test_invalid_utf8_then_success(self):
        value, calls, actual = self.request([b'\xff\x81{', self.ok])
        self.assertEqual(value[0]['account_nm'], '매출액')
        self.assertEqual((calls, actual), (2, 2))

    def test_html_truncated_json_then_success(self):
        _, calls, actual = self.request([b'<html>temporary</html>', b'{"status":', self.ok])
        self.assertEqual((calls, actual), (3, 3))

    def test_invalid_schema_then_success(self):
        _, calls, _ = self.request([b'{"status":"000"}', self.ok])
        self.assertEqual(calls, 2)

    def test_empty_success_envelope_not_no_data(self):
        _, calls, _ = self.request([b'{"status":"000","list":[]}', self.ok])
        self.assertEqual(calls, 2)

    def test_timeout_then_success(self):
        _, calls, _ = self.request([TimeoutError('PRIVATE_TEST_KEY'), self.ok])
        self.assertEqual(calls, 2)

    def test_http_503_retries_not_403(self):
        def err(code):
            return dr.urllib.error.HTTPError('https://host/?key=PRIVATE_TEST_KEY', code, 'x', {}, io.BytesIO(b''))
        _, calls, _ = self.request([err(503), self.ok])
        self.assertEqual(calls, 2)
        with self.assertRaises(dr.DartRequestError) as ctx:
            self.request([err(403), self.ok])
        self.assertEqual(ctx.exception.attempts, 1)
        self.assertNotIn('PRIVATE_TEST_KEY', str(ctx.exception))

    def test_exhausted_parse_has_diagnostics_without_body(self):
        with self.assertRaises(dr.DartRequestError) as ctx:
            self.request([b'PRIVATE_TEST_KEY'] * 3)
        self.assertEqual(ctx.exception.kind, 'JSONDecodeError')
        self.assertEqual(ctx.exception.attempts, 3)
        self.assertNotIn('PRIVATE_TEST_KEY', str(ctx.exception))

    def test_definitive_no_data_no_retry(self):
        value, calls, _ = self.request([b'{"status":"013"}'])
        self.assertEqual((value, calls), ([], 1))
        value, calls, _ = self.request([b'{"status":"013"}'], endpoint='list.json')
        self.assertEqual((value, calls), ({'list': [], 'total_page': 0}, 1))

    def test_quota_and_auth_not_retried(self):
        for code in ('010', '011', '012', '020'):
            with self.subTest(code=code):
                with self.assertRaises(dr.DartRequestError) as ctx:
                    self.request([json.dumps({'status': code, 'message': 'PRIVATE_TEST_KEY'}).encode()])
                self.assertEqual(ctx.exception.attempts, 1)
                self.assertFalse(ctx.exception.retryable)
                self.assertNotIn('PRIVATE_TEST_KEY', str(ctx.exception))

    def test_quota_opens_run_scoped_circuit(self):
        client=dr.Client('private',sleeper=lambda _:None)
        with mock.patch.object(dr.urllib.request,'urlopen',side_effect=[io.BytesIO(b'{"status":"020"}')]) as request:
            with self.assertRaises(dr.DartRequestError):
                client.request(self.endpoint)
            with self.assertRaises(dr.DartRequestError) as ctx:
                client.request('list.json')
            self.assertEqual(ctx.exception.kind,'provider_circuit_open')
            self.assertEqual(ctx.exception.status,'020')
            self.assertEqual((client.calls,request.call_count),(1,1))

    def test_retry_counts_actual_budget(self):
        client = dr.Client('secret', budget=2, sleeper=lambda _: None)
        with mock.patch.object(dr.urllib.request, 'urlopen', side_effect=[io.BytesIO(b'{'), io.BytesIO(b'{')]) as request:
            with self.assertRaises(dr.DartRequestError) as ctx:
                client.request(self.endpoint)
            self.assertEqual(ctx.exception.kind, 'request_budget_exhausted')
            self.assertEqual((client.calls, request.call_count), (2, 2))

    def test_budget_thread_safe(self):
        client = dr.Client('secret', budget=3, sleeper=lambda _: None)
        with mock.patch.object(dr.urllib.request, 'urlopen', side_effect=lambda *a, **k: io.BytesIO(self.ok)) as request:
            with dr.ThreadPoolExecutor(max_workers=5) as pool:
                futures = [pool.submit(client.request, self.endpoint) for _ in range(10)]
            self.assertEqual(sum(f.exception() is None for f in futures), 3)
            self.assertEqual((client.calls, request.call_count), (3, 3))

    def test_zip_non_zip_then_success_and_provider_status(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as archive:
            archive.writestr('document.xml', '<P>정상 공시</P>')
        data, calls, _ = self.request([b'html', buf.getvalue()], endpoint='document.xml')
        self.assertEqual((data, calls), (buf.getvalue(), 2))
        with self.assertRaises(dr.DartRequestError) as ctx:
            self.request([b'<result><status>020</status></result>'], endpoint='document.xml')
        self.assertEqual(ctx.exception.status, '020')
        self.assertEqual(ctx.exception.attempts, 1)

    def test_retry_after_is_bounded(self):
        client=dr.Client('secret', sleeper=mock.Mock())
        error=dr.urllib.error.HTTPError('https://host/?key=secret',429,'x',{'Retry-After':'999'},io.BytesIO(b''))
        with mock.patch.object(dr.urllib.request,'urlopen',side_effect=[error,io.BytesIO(self.ok)]):
            client.request(self.endpoint)
        client.sleep.assert_called_once_with(30)

    def test_dart_temporary_status_retried(self):
        _,calls,_=self.request([b'{"status":"800"}',self.ok])
        self.assertEqual(calls,2)

    def test_list_pagination_metadata_preserved(self):
        obj = {'status': '000', 'total_page': 2, 'list': [{'rcept_no':'1','report_nm':'공시','rcept_dt':'20261217'}]}
        result, calls, _ = self.request([json.dumps(obj).encode()], endpoint='list.json')
        self.assertEqual((result, calls), (obj, 1))


class ReplayAPI:
    """Synthetic responses, never calls DART."""
    calls = 0
    def __init__(self, fail_period=None, fail_doc=False, fail_list=False, no_data=False, downgrade=False):
        self.fail_period = fail_period
        self.fail_doc = fail_doc
        self.fail_list = fail_list
        self.no_data = no_data
        self.downgrade = downgrade
        self.notice = {'rcept_no': '20261114000001', 'report_nm': '분기보고서 (2026.09)', 'rcept_dt': '20261114'}

    def corporations(self):
        return {'005930': 'corp'}

    def request(self, endpoint, **params):
        self.calls += 1
        if endpoint == 'list.json':
            if self.fail_list:
                raise dr.DartRequestError(endpoint, 'JSONDecodeError', 3, retryable=True)
            return {'total_page': 1, 'list': [self.notice]} if params['pblntf_ty']=='A' else {'total_page': 0, 'list': []}
        if endpoint == 'document.xml':
            if self.fail_doc:
                raise dr.DartRequestError(endpoint, 'invalid_zip', 3, retryable=True)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as archive:
                archive.writestr('report.xml', '<P>정상 원문 공급계약</P>')
            return buf.getvalue()
        quarter = next(q for q, code in dr.pf.REPORTS.items() if code == params['reprt_code'])
        year = params['bsns_year']
        if (year, quarter) == self.fail_period:
            if self.downgrade:
                if params['fs_div']=='CFS':
                    return []
            elif self.no_data:
                return []
            else:
                raise dr.DartRequestError(endpoint, 'JSONDecodeError', 3, retryable=True)
        return rows(100, 10, quarter*20, quarter*5, '20260515000001')


class PreservationTests(unittest.TestCase):
    now = dt.datetime(2026, 12, 17, 18, 0, tzinfo=dt.timezone.utc)
    code, name = '005930', '삼성전자'

    def make(self, api, previous=None, now=None):
        return dr.collect(api, 'corp', self.code, self.name, now or self.now, previous)

    def test_persistent_failure_preserves_exact_prior_and_marks_derived(self):
        old = self.make(ReplayAPI())
        new = self.make(ReplayAPI((2025,1)), old, self.now + dt.timedelta(hours=1))
        raw = {(r['year'],r['quarter']): r for r in new['rawReports']}
        prior = {(r['year'],r['quarter']): r for r in old['rawReports']}
        self.assertEqual(raw[(2025,1)]['rows'], prior[(2025,1)]['rows'])
        self.assertEqual(raw[(2025,1)]['observedAt'], self.now.isoformat())
        self.assertTrue(raw[(2025,1)]['retained'])
        self.assertTrue(next(q for q in new['quarters'] if q['period']=='2025 Q2')['usesRetainedData'])
        self.assertEqual((new['status'],new['assessment']['status']),('partial','hold'))
        self.assertEqual(new['lastCompleteAt'], old['checkedAt'])
        self.assertEqual(new['collectionIssues'][0]['attempts'], 3)

    def test_no_data_not_confused_with_transient_error(self):
        old = self.make(ReplayAPI())
        new = self.make(ReplayAPI((2025,1), no_data=True), old)
        self.assertEqual(new['collectionIssues'][0]['errorType'],'unexpected_no_data')
        self.assertTrue(new['collectionIssues'][0]['retained'])

    def test_basis_downgrade_does_not_overwrite_connected(self):
        old = self.make(ReplayAPI())
        new = self.make(ReplayAPI((2025,1), downgrade=True), old)
        self.assertEqual(new['collectionIssues'][0]['errorType'],'basis_downgrade')
        self.assertEqual(next(r for r in new['rawReports'] if (r['year'],r['quarter'])==(2025,1))['basis'],'CFS')

    def test_no_previous_missing_report_not_fabricated(self):
        new = self.make(ReplayAPI((2025,1)))
        self.assertEqual(len(new['rawReports']),10)
        self.assertFalse(new['collectionIssues'][0]['retained'])
        self.assertEqual(new['assessment']['status'],'hold')

    def test_repeat_failure_preserves_original_date_and_recovery_clears_flags(self):
        old = self.make(ReplayAPI())
        first = self.make(ReplayAPI((2025,1)),old,self.now+dt.timedelta(hours=1))
        second = self.make(ReplayAPI((2025,1)),first,self.now+dt.timedelta(hours=2))
        self.assertEqual(second['collectionIssues'][0]['observedAt'],self.now.isoformat())
        recovered = self.make(ReplayAPI(),second,self.now+dt.timedelta(hours=3))
        self.assertEqual(recovered['status'],'ok')
        self.assertFalse(recovered['collectionIssues'])
        self.assertFalse(any(r['retained'] for r in recovered['rawReports']))

    def test_original_document_and_filing_list_retained_but_hold(self):
        old = self.make(ReplayAPI())
        new = self.make(ReplayAPI(fail_doc=True, fail_list=True),old,self.now+dt.timedelta(hours=1))
        self.assertEqual(new['documents'][0]['textDigest'],old['documents'][0]['textDigest'])
        self.assertEqual(new['documents'][0]['status'],'retained')
        self.assertEqual(new['filings'],old['filings'])
        self.assertTrue(new['filingsRetained'])
        self.assertEqual(new['assessment']['status'],'hold')

    def test_changed_receipt_is_not_replaced_by_old_document(self):
        old = self.make(ReplayAPI())
        api = ReplayAPI(fail_doc=True)
        api.notice = {**api.notice,'rcept_no':'20261217000001'}
        new = self.make(api, old)
        self.assertEqual(new['documents'][0]['status'],'unavailable')
        self.assertNotIn('textDigest',new['documents'][0])

    def test_index_partial_and_then_recovery(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            pilot = [(self.code,self.name)]
            args = dict(key='test',pilot=pilot)
            ok = dr.run(root,self.now,client_factory=lambda _:ReplayAPI(),**args)
            bad = dr.run(root,self.now+dt.timedelta(hours=1),client_factory=lambda _:ReplayAPI((2025,1)),**args)
            self.assertEqual((ok['complete'],bad['complete'],bad['partial'],bad['received']),(1,0,1,1))
            self.assertEqual(bad['rows'][0]['retainedReportCount'],1)
            self.assertEqual(bad['rows'][0]['issueCount'],1)
            self.assertEqual(bad['rows'][0]['assessment']['status'],'hold')
            recovery = dr.run(root,self.now+dt.timedelta(hours=2),client_factory=lambda _:ReplayAPI(),retry_incomplete=True,**args)
            self.assertEqual(recovery['complete'],1)
            self.assertEqual(recovery['issueCount'],0)
            self.assertEqual(len(list((root/'research/disclosures'/self.code).glob('*.json'))),3)

    def test_total_failure_index_and_details_retain_but_not_fresh(self):
        with tempfile.TemporaryDirectory() as path:
            root=Path(path); pilot=[(self.code,self.name)]
            dr.run(root,self.now,key='test',pilot=pilot,client_factory=lambda _:ReplayAPI())
            index=dr.run(root,self.now+dt.timedelta(hours=1),pilot=pilot,key='')
            detail=json.loads((root/'docs/data/disclosures/005930.json').read_text())
            self.assertEqual((index['status'],index['failed'],index['received']),('error',1,0))
            self.assertEqual(detail['assessment']['status'],'hold')
            self.assertEqual(detail['lastCompleteAt'],self.now.isoformat())
            self.assertEqual(len(detail['rawReports']),11)
            self.assertTrue(detail['retainedObservation'])

    def test_retry_complete_reuses_without_key_or_client(self):
        with tempfile.TemporaryDirectory() as path:
            root=Path(path); pilot=[(self.code,self.name)]
            dr.run(root,self.now,key='test',pilot=pilot,client_factory=lambda _:ReplayAPI())
            before=(root/'docs/data/disclosures/005930.json').read_bytes()
            result=dr.run(root,self.now+dt.timedelta(hours=1),pilot=pilot,retry_incomplete=True)
            self.assertEqual((result['complete'],result['reused']),(1,1))
            self.assertEqual((root/'docs/data/disclosures/005930.json').read_bytes(),before)

    def test_atomic_serialization_failure_leaves_old_bytes(self):
        with tempfile.TemporaryDirectory() as path:
            p=Path(path)/'x.json'
            dr.atomic_save(p,{'value':1}); before=p.read_bytes()
            with self.assertRaises(ValueError):
                dr.atomic_save(p,{'value':float('nan')})
            self.assertEqual(p.read_bytes(),before)
            self.assertEqual(list(Path(path).iterdir()),[p])

    def test_offline_does_not_promote_partial_observation(self):
        with tempfile.TemporaryDirectory() as path:
            root=Path(path); pilot=[(self.code,self.name)]
            dr.run(root,self.now,key='test',pilot=pilot,client_factory=lambda _:ReplayAPI((2025,1)))
            result=dr.run(root,self.now,pilot=pilot,offline=True)
            self.assertEqual(result['rows'][0]['assessment']['status'],'hold')
            self.assertEqual(result['mode'],'offline')

    def test_incomplete_success_report_preserves_known_accounts(self):
        old=self.make(ReplayAPI())
        class Reduced(ReplayAPI):
            def request(self,endpoint,**params):
                value=super().request(endpoint,**params)
                if endpoint=='fnlttSinglAcntAll.json' and params['bsns_year']==2025 and params['reprt_code']=='11013':
                    return [r for r in value if r['account_id']!='ifrs-full_Revenue']
                return value
        result=self.make(Reduced(),old)
        self.assertEqual(result['collectionIssues'][0]['errorType'],'financial_account_regression')
        self.assertTrue(result['collectionIssues'][0]['retained'])

    def test_partial_main_signals_failure_after_publication(self):
        with mock.patch.object(dr,'run',return_value={'status':'partial'}), mock.patch('sys.argv',['disclosure_research.py']):
            with self.assertRaisesRegex(RuntimeError,'coverage incomplete'):
                dr.main()

    def test_repeated_declared_pagination_is_error(self):
        class API:
            def request(self,endpoint,**params):
                return {'total_page':2,'list':[{'rcept_no':'1','report_nm':'공시'}]}
        with self.assertRaises(dr.DartRequestError) as ctx:
            dr.filings(API(),'corp',self.now.date())
        self.assertEqual(ctx.exception.kind,'pagination_incomplete')

    def test_corrupt_previous_file_not_overwritten(self):
        with tempfile.TemporaryDirectory() as path:
            root=Path(path); pilot=[(self.code,self.name)]
            p=root/'docs/data/disclosures/005930.json';p.parent.mkdir(parents=True)
            p.write_bytes(b'{corrupt')
            result=dr.run(root,self.now,pilot=pilot,key='test',client_factory=lambda _:ReplayAPI())
            self.assertEqual(p.read_bytes(),b'{corrupt')
            self.assertEqual(result['failed'],1)



if __name__ == '__main__':
    unittest.main()
