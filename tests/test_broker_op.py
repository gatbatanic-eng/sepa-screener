import json, unittest
from unittest.mock import patch
from datetime import date
from pathlib import Path
from fpd.broker_reports import listings, evidence, tokens, attachment
from fpd.broker_op import parse_table, read_report, combine, build

class TestBroker(unittest.TestCase):
    def setUp(self):
        self.sample=[1,44,47,[[44,[(1,'십억원'),(6,'IFRS'),(11,'연결'),(23,'2024'),(37,'2025'),(46,'2026F'),(59,'2027F'),(69,'2027')]],
            [45,[(0,'매출액'),(21,'4,024.5'),(35,'3,971.1'),(45,'4,029.4'),(58,'4,025.2')]],
            [47,[(0,'영업이익'),(23,'184.9'),(36,'167.2'),(46,'176.0'),(59,'199.0')]]]]
        self.r=dict(code='005300',symbol=True,broker='키움증권',listed='2026-12-24',dates=['2026-12-24'],seen='2026-12-31T05:00:00Z',
                    tables=[self.sample],url='https://stock.pstatic.net/stock-research/company/39/20261224_company_554883000.pdf')
    def test_numeric(self):
        x=parse_table(self.sample,self.r)
        self.assertEqual((x['op'],x['sales'],x['scope']),(199000000000,4025200000000,'연결'))
        self.sample[3][2][1][-1]=(58,'(19.9)')
        self.assertEqual(parse_table(self.sample,self.r)['op'],-19900000000)
        self.sample[3][2][1][-1]=(61,'0.0')
        self.assertEqual(parse_table(self.sample,self.r)['op'],0)
    def test_ambiguous(self):
        for invalid in ('2027','2027A','1Q27F','2026F'):
            self.sample[3][0][1][6]=(59,invalid)
            self.assertIsNone(parse_table(self.sample,self.r))
    def test_margin(self):
        self.sample[3][2][1][0]=(0,'영업이익률')
        self.assertIsNone(parse_table(self.sample,self.r))
    def test_units(self):
        self.sample[3][0][1][0]=(1,'천달러')
        self.assertIsNone(parse_table(self.sample,self.r))
    def test_symbol_date(self):
        for attr,v in [('symbol',False),('dates',[])]:
            self.assertIsNone(read_report(dict(self.r,**{attr:v}),{})[0])
    def test_history(self):
        a=dict(broker='A',scope='연결',op=0,published='2026-05-01',method='pdf')
        rows=[a,dict(a,op=2,published='2026-08-12'),dict(a,op=-5,published='2026-10-09'),
           dict(a,op=-5,published='2026-11-30'),dict(a,scope='별도',op=42,published='2026-12-03'),
           dict(a,broker='B',published='2026-12-04'),dict(a,published='2027-01-01')]
        h,n=combine(rows[::-1],'2026-12-31')
        self.assertEqual([r.get('direction') for r in h],[None,'up','down','flat',None,None])
        self.assertNotIn('pct',h[1])
        self.assertEqual(h[2]['priorDate'],'2026-08-12')
        h,n=combine([a,a,dict(a,op=2)],'2026-12-31')
        self.assertEqual((h,n),([],1))
    def test_no_cross_source_or_unsupported(self):
        a=dict(broker='AA',scope='미표기',op=3,published='2026-08-20',method='pdf')
        h,n=combine([a,dict(a,published='2026-12-20',op=5)],'2026-12-31')
        self.assertNotIn('delta',h[1])
    def test_listing(self):
        item=dict(itemCode='005300',writeDate='2026-12-24',brokerName='키움증권',nid='123')
        with patch('fpd.broker_reports.get_json',return_value={'items':[item,dict(item,itemCode='105300')]}):
            self.assertEqual(len(listings(None,'005300',date(2026,12,31))),1)
        with patch('fpd.broker_reports.get_json',return_value=dict(item,attachUrl='https://test.local/report.pdf')):
            with self.assertRaises(ValueError):attachment(None,dict(nid='123',code='005300',broker='키움증권'))
    def test_real_table(self):
        data={'markets':{'kr':{'005300':{}}},'asOf':'2026-12-31'}
        f=build(data,{'k':self.r},[],{'checked':'2026-12-31','stats':{}})
        self.assertTrue(f['symbols']['005300'][0]['fresh'])
        self.assertEqual(f['symbols']['005300'][0]['op'],199000000000)

    def test_printed(self):
        a=dict(broker='A',scope='연결',op=129,published='2026-05-18',method='review')
        h,_=combine([a,dict(a,published='2026-11-16',op=158,printedPrior=131)],'2026-12-31')
        self.assertEqual(h[1]['delta'],27)
        self.assertNotIn('priorDate',h[1])
        self.assertEqual(h[1]['comparison'],'printed')

    def test_explicit(self):
        from fpd.broker_reports import changes
        detail='(원, 십억원)  현재   직전   변동\n영업이익(27E) 47.7 46.6 ▲'
        self.assertEqual(changes(detail,1),[dict(page=1,op=47700000000,prior=46600000000)])
        self.assertFalse(changes(detail.replace('현재','시장'),1))
        revised='(억원) 변경전 변경후 증감\n2026E 2027E 2026E 2027E 2026E 2027E\n영업이익 326 345 295 312 -9.7% -9.5%'
        self.assertEqual(changes(revised,2),[dict(page=2,op=31200000000,prior=34500000000)])
        self.r['changes']=changes(revised,2)
        self.assertNotIn('printedPrior',read_report(self.r,{})[0])
        self.r['changes'][0]['op']=199000000000
        self.assertEqual(read_report(self.r,{})[0]['printedPrior'],34500000000)

    def test_source_and_date(self):
        for extra in (dict(broker='한국IR협의회'),dict(dates=['2026-12-23'])):
            self.assertIsNone(read_report(dict(self.r,**extra),{})[0])
    def test_ignore_growth_under_same_header(self):
        later=[1,44,52,self.sample[3][:-1]+[[52,[(0,'영업이익'),(46,'9.5'),(59,'12.8')]]]]
        self.r['tables']=[later,self.sample]
        self.assertEqual(read_report(self.r,{})[0]['op'],199000000000)

    def test_archived_prior(self):
        self.r['broker']='유진투자증권'
        old=[(1,'영업이익'),(12,'(26E)'),(21,'176.0'),(30,'170.0')]
        curr=[(1,'영업이익'),(12,'(27E)'),(21,'199.0'),(30,'188.0')]
        self.sample[3][:0]=[[41,old],[42,curr]]
        self.assertEqual(read_report(self.r,{})[0]['printedPrior'],188000000000)
        curr[2]=(21,'198.0')
        self.assertNotIn('printedPrior',read_report(self.r,{})[0])
