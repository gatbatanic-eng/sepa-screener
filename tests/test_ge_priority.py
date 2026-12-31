import unittest, json
from datetime import date
from fpd.ge_priority import targets, flow, annual_kr, now
from unittest.mock import patch

class TestPriority(unittest.TestCase):
    def test_flow(self):
        days=['20261230','20261229','20261228','20261224','20261223']
        rows={d:[10,-30] for d in days}
        rows[days[0]]=[-5,0]
        self.assertEqual(flow(rows,days[0],'KIS',days)['1'],[-1,0])
        self.assertEqual(flow(rows,days[0],'KIS',days)['5'],[1,-1])
        rows[days[2]]=[None,0]
        self.assertNotIn('5',flow(rows,days[0],'KIS',days))
        rows.pop(days[0])
        self.assertIsNone(flow(rows,days[0],'KIS',days))
        rows[days[0]]=[0,None]
        self.assertIsNone(flow(rows,days[0],'KIS',days))
    def test_selection(self):
        d=now().date().isoformat()
        book=dict(schema=3,orders=False,status='NOT_APPROVED',proof={'day':d},date=d,candidates=[['005930'],['0130A0']])
        gc=dict(schema=2,orders=False,tests=True,markets={'kr':dict(day=d,rows=[dict(code='005930')]),'us':dict(day=d,rows=[dict(code='BRK.B')])})
        stocks={'kr':[dict(code='000660',status='OK',passAll=True)],'us':[]}
        def collect():
            return targets('const freeLive='+json.dumps(book)+';',gc,stocks,dict(markets={'KR':{'priceAsOf':d}}))
        self.assertEqual(list(collect()['kr']),['005930','0130A0','000660'])
        self.assertEqual(len(collect()['kr']['005930']),2)
        book['candidates'].append(['005930'])
        with self.assertRaises(ValueError):collect()
        book['candidates']=[['../secret']]
        with self.assertRaises(ValueError):collect()
        book['orders']=True
        with self.assertRaises(ValueError):collect()
    def test_unavailable(self):
        with patch('fpd.ge_priority.fetch_annual',return_value=[]):
            self.assertIsNone(annual_kr(None,'000000',date.today()))

    def test_fiscal_close(self):
        from fpd.provider_naver import parse_annual
        class Stub:
            def get(self,*args,**kwargs):return self
            def raise_for_status(self):pass
            def json(self):
                return {'itemCode':'000001','financePeriodType':'annual','financeInfo':{
                    'trTitleList':[{'key':'202512','isConsensus':'N'},{'key':'202612','isConsensus':'Y'}],
                    'rowList':[{'title':'EPS','columns':{'202512':{'value':9},'202612':{'value':0}}}]}}
        self.assertEqual(annual_kr(Stub(),'000001',date(2026,12,31))['eps'],0)
        self.assertIsNone(annual_kr(Stub(),'000001',date(2027,1,1)))

    def test_estimate(self):
        from fpd.annual_candidates import parse_kis, merge
        d=date(2026,12,31)
        obj=dict(rt_cd='0',output1=dict(sht_cd='A005930',estdate='20261118'),
                 output4=[dict(dt=x) for x in ['2023.12','2024.12','2025.12','2026.12E','2027.12E']],
                 output2=[dict(data4='100',data5='200') for i in range(6)])
        obj['output2'][2]['data5']='-4'
        rows,s=parse_kis(obj,'005930',d)
        self.assertEqual([r['period'] for r in rows],['2026-12-31','2027-12-31'])
        self.assertEqual(rows[1]['op'],-400000000)
        self.assertFalse('eps' in rows[1])
        self.assertFalse(parse_kis(obj,'000660',d)[0])
        self.assertFalse(parse_kis(obj,'005930',date(2026,9,30))[0])
        r={'estimate':dict(period='2026-12-31',source='NAVER')}
        merge(r,rows,[],d)
        self.assertEqual(r['estimate']['source'],'NAVER')
        self.assertEqual(r['annual']['2027']['sales'],20000000000)
        obj['output4'][4]['dt']='2027.12'
        self.assertEqual(len(parse_kis(obj,'005930',d)[0]),1)
    def test_issuer(self):
        from fpd.annual_candidates import parse_yahoo
        v=dict(avg=42,numberOfAnalysts=1)
        obj=dict(price=dict(symbol='LEN',longName='Lennar Corp'),earningsTrend=dict(trend=[
            dict(period='+1y',endDate='2027-11-30',earningsEstimate=v,revenueEstimate=v)]))
        d=date(2026,12,31)
        self.assertIsNone(parse_yahoo(obj,'LEN',d,issuer=True)[0][0]['eps'])
        self.assertFalse(parse_yahoo(obj,'ABC',d)[0])
        v['numberOfAnalysts']=0
        self.assertFalse(parse_yahoo(obj,'LEN',d)[0])

    def test_kr_sales_units(self):
        from fpd.annual_candidates import merge
        current=dict(period='2026-12-31',source='NAVER',sales=933200000000)
        other=dict(period='2027-12-31',source='Yahoo',sales=1103750000,eps=2544)
        record={'estimate':current}
        merge(record,[],[other],date(2026,12,31))
        value=record['annual']['2027']
        self.assertIsNone(value['sales'])
        self.assertEqual(value['eps'],2544)
        self.assertEqual(value['salesStatus'],'scale_review')
        self.assertEqual(record['estimate'],current)
        item={}
        merge(item,[],[other],date(2027,1,1),279000000000)
        self.assertIsNone(item['estimate']['sales'])
        good={}
        merge(good,[],[dict(other,sales=1103750000000)],date(2027,1,1),279000000000)
        self.assertEqual(good['estimate']['sales'],1103750000000)
