"""Observation feed for the public Golden Entry candidate lists. No account or order calls.
Do not modify the fixed FPD panels or backdate analyst observations.
"""
import json, logging, math, os, re, time
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from urllib.parse import quote

import requests
from fpd.annual_candidates import enrich, check_us
from fpd.provider_naver import fetch_annual

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'docs/data/fundamentals/candidates.json'
SITE = 'https://golden-entry-private-research.pages.dev/'
KIS = 'https://openapi.koreainvestment.com:9443'
HEAD = {'User-Agent':'Mozilla/5.0', 'Referer':'https://m.stock.naver.com/'}
logging.getLogger('yfinance').setLevel(logging.CRITICAL)

def now():
    return datetime.now(timezone.utc)

def load(path):
    return json.loads((ROOT/path).read_bytes())

def number(x):
    try:
        v = float(str(x).replace(',', '').strip())
        return v if math.isfinite(v) else None
    except (TypeError,ValueError):
        return None

def day(s):
    if not isinstance(s,str) or date.fromisoformat(s).isoformat()!=s:
        raise ValueError('date')
    if not 0 <= ((now()+timedelta(hours=9)).date()-date.fromisoformat(s)).days <= 10:
        raise ValueError('old/future source')
    return s

def download(url):
    r=requests.get(url,timeout=25,allow_redirects=False)
    if r.status_code!=200 or len(r.content)>24000000:
        raise ValueError('public feed unavailable')
    return r.content.decode('utf-8')

def targets(html,gc,stocks,meta):
    # JSON only. Never run code from the dashboard or use provider-supplied URLs.
    doc=json.JSONDecoder().raw_decode(html.split('const freeLive=',1)[1].lstrip())[0]
    if doc.get('schema')!=3 or doc['orders'] is not False or doc['status']!='NOT_APPROVED' or doc['proof']['day']!=doc['date']:
        raise ValueError('free feed')
    if gc.get('schema')!=2 or gc['orders'] is not False or gc['tests'] is not True:
        raise ValueError('GC feed')
    result={'kr':{},'us':{}}
    def add(m,c,group,d):
        if not isinstance(c,str) or not re.fullmatch(r'[0-9A-Z]{6}' if m=='kr' else r'[A-Z][A-Z0-9.-]{0,14}',c):
            raise ValueError('invalid ticker')
        item=result[m].setdefault(c,{})
        if group in item: raise ValueError('duplicate candidate')
        item[group]=day(d)
    for row in doc['candidates']:
        add('kr',row[0],'regular',doc['date'])
    for m in result:
        b=gc['markets'][m]
        for r in b['rows']: add(m,r['code'],'gc15',b['day'])
        for r in stocks[m]:
            if r.get('status')=='OK' and r.get('passAll') is True:
                add(m,r['code'],'trend',meta['markets'][m.upper()]['priceAsOf'])
    if not doc['candidates'] or not result['us'] or len(result['kr'])>1400 or len(result['us'])>650:
        raise ValueError('unexpected list size')
    return result

def direction(x):
    return (x>0)-(x<0)

def flow(rows,session,provider,dates):
    # Require both fields on the requested close. Never turn a null into neutral.
    if session not in rows: return None
    out={'day':session,'source':provider}
    for length in (1,5,20):
        keys=dates[:length]
        if len(keys)!=length or keys[0]!=session or any(k not in rows for k in keys): continue
        values=[rows[k] for k in keys]
        if not all(len(v)==2 and all(type(x) in (int,float) and math.isfinite(x) and int(x)==x for x in v) for v in values):continue
        out[str(length)]=[direction(sum(col)) for col in zip(*values)]
    return out if '1' in out else None

class Kis:
    def __init__(self):
        self.s=requests.Session()
        self.key=os.environ.pop('KIS_APP_KEY','').strip()
        self.secret=os.environ.pop('KIS_APP_SECRET','').strip()
        self.token=None
        self.state='unused'
        self.calls=0
    def login(self):
        if not self.key or not self.secret:
            self.state='not_configured'
            return
        self.state='auth_error'
        for attempt in range(2):
            resp=self.s.post(KIS+'/oauth2/tokenP',json={'grant_type':'client_credentials','appkey':self.key,'appsecret':self.secret},timeout=12,allow_redirects=False)
            data=resp.json()
            if resp.status_code==200 and data.get('access_token'):
                self.token=data['access_token']
                self.state='authenticated'
                return
            if attempt==0 and data.get('error_code')=='EGW00133':
                time.sleep(65)
            else: return
    def investor(self,c):
        if self.state=='unused':self.login()
        if not self.token:return {}
        time.sleep(1.1)
        self.calls+=1
        resp=self.s.get(KIS+'/uapi/domestic-stock/v1/quotations/inquire-investor',
            params={'FID_COND_MRKT_DIV_CODE':'J','FID_INPUT_ISCD':c},
            headers={'authorization':'Bearer '+self.token,'appkey':self.key,'appsecret':self.secret,
                     'custtype':'P','tr_id':'FHKST01010900','Content-Type':'application/json; charset=utf-8'},
            timeout=10,allow_redirects=False)
        obj=resp.json()
        if resp.status_code!=200 or obj.get('rt_cd')!='0':return {}
        return {r['stck_bsop_date']:[number(r.get(k)) for k in ('frgn_ntby_qty','orgn_ntby_qty')] for r in obj['output']}

def naver_flow(c):
    r=requests.get('https://m.stock.naver.com/api/stock/'+c+'/trend',headers=HEAD,timeout=10)
    r.raise_for_status()
    return {v['bizdate'].replace('-',''):[number(v.get(k)) for k in ('foreignerPureBuyQuant','organPureBuyQuant')] for v in r.json()}

def annual_kr(session,c,asof):
    # Provider explicitly flags consensus. Keep a still-estimated year on its
    # final calendar day, never include past year ends or realized results.
    rows=fetch_annual(session,c,asof-timedelta(days=1))
    if not rows:return None
    r=min(rows,key=lambda x:x['periodEnd'])
    return dict(source='NAVER',period=r['periodEnd'],eps=r['eps']['avg'],sales=r['revenue']['avg'],
                op=r['operatingIncome'],currency='KRW',observed=now().isoformat())

def us_data(c,asof,need_est=True,need_inst=True):
    import yfinance as yf
    ticker=yf.Ticker(c.replace('.','-'))
    est=inst=None
    estate=istate='unavailable'
    if need_est:
        try:
            data=ticker.earnings_estimate
            try:sales=ticker.revenue_estimate
            except Exception:sales={}
            for k in ('0y','+1y'):
                eps=number(data.loc[k,'avg']) if k in data.index else None
                rev=number(sales.loc[k,'avg']) if hasattr(sales,'loc') and k in sales.index else None
                count=number(data.loc[k,'numberOfAnalysts']) if k in data.index and 'numberOfAnalysts' in data else None
                if eps is None and rev is None:continue
                if count==0 and rev is None:continue
                est=dict(source='Yahoo',period=k,eps=eps,sales=rev,analysts=count,observed=now().isoformat())
                estate='ok'
                break
        except Exception:estate='error'
        if not est:
            try:
                r=requests.get('https://api.nasdaq.com/api/analyst/'+quote(c,safe='')+'/earnings-forecast',headers={'User-Agent':'Mozilla/5.0','Accept':'application/json','Origin':'https://www.nasdaq.com'},timeout=9)
                r.raise_for_status()
                table=(r.json().get('data') or {}).get('yearlyForecast') or {}
                for obj in table.get('rows') or []:
                    eps=number(obj.get('consensusEPSForecast'))
                    period=str(obj.get('fiscalEnd',''))
                    if eps is not None and re.fullmatch(r'[A-Za-z0-9 /.-]{4,18}',period) and str(asof.year)<=period[-4:]:
                        est=dict(source='Nasdaq',period=period,eps=eps,observed=now().isoformat())
                        estate='ok'
                        break
            except Exception:estate='error'
    if need_inst:
        try:
            holders=ticker.institutional_holders
            # Delayed top-holder filings, never infer foreign buying or daily flow.
            buckets={}
            for _,row in holders.iterrows():
                stamp=str(row['Date Reported'])[:10]
                val=number(row.get('pctChange'))
                if val is not None and date.fromisoformat(stamp)<=asof:
                    buckets.setdefault(stamp,[]).append(val)
            if buckets:
                t=max(buckets)
                a=buckets[t]
                inst=dict(source='Yahoo',reported=t,sample=len(a),increased=sum(x>0 for x in a),
                          decreased=sum(x<0 for x in a),observed=now().isoformat())
                istate='ok'
        except Exception:istate='error'
    return est,estate,inst,istate

def run():
    meta=load('docs/research/collection_status.json')
    stocks={m:load('docs/data/latest_'+m+'.json') for m in ('kr','us')}
    lists=targets(download(SITE),json.loads(download(SITE+'gc15-live.json')),stocks,meta)
    old=load(OUT) if OUT.exists() else {}
    started=now()
    timer=time.monotonic()
    today=(started+timedelta(hours=9)).date()
    batch=today.isoformat()
    session=max(day(meta['markets']['KR']['priceAsOf']),max(g.get('regular','') for g in lists['kr'].values()))
    ds=session.replace('-','')
    hist={}
    for path in sorted((ROOT/'research/nhplug/flow_history').glob('*.json'))[-4:]:
        hist.update(load(path))
    dates=sorted((k for k in hist if k<=ds),reverse=True)[:20]
    if not dates or dates[0]!=ds: dates=[ds]
    out={'version':3,'schema':1,'orders':False,'asOf':batch,'session':session,'markets':{},'stats':{}}
    kis=Kis()
    # Priority is regular candidates, GC15, then non-overlapping trend qualifiers.
    for m in ('kr','us'):
        target=out['markets'][m]={}
        for c,groups in lists[m].items():
            prev=old.get('markets',{}).get(m,{}).get(c,{})
            rec=target[c]={'groups':groups}
            if old.get('asOf')==batch and prev.get('groups')==groups:
                rec.update(prev)
            if m=='us':rec['flowStatus']='not_supported'
            elif (rec.get('flow') or {}).get('day')!=ds:
                rec.pop('flow',None)
            if m=='kr':
                nh=flow({k:hist[k][c][:2] for k in dates if k in hist and c in hist[k]},ds,'NH',dates)
                if nh:rec['flow']=nh
                rec['flowStatus']='ok' if rec.get('flow') else 'pending'
    if old.get('version')==3 and old.get('asOf')==batch and old.get('session')==session and old.get('markets')==out['markets']:
        if started-datetime.fromisoformat(old['checked'])<timedelta(hours=6):
            print('Candidate feed already checked this window')
            return
    def collect_flows():
        for c,rec in out['markets']['kr'].items():
            if rec.get('flow',{}).get('source') in ('NH','KIS'):continue
            if (now()-started).total_seconds()>1000:
                if not rec.get('flow'):rec['flowStatus']='deadline'
                continue
            for provider,fetch in [('KIS',kis.investor),('NAVER',naver_flow)]:
                if provider=='NAVER' and rec.get('flow'):break
                try:
                    v=flow(fetch(c),ds,provider,dates)
                    if v:
                        rec.update(flow=v,flowStatus='ok')
                        break
                except Exception:pass
            if not rec.get('flow'):rec['flowStatus']='unverified'
    def estimates():
        s=requests.Session()
        s.headers.update(HEAD)
        for c,rec in out['markets']['kr'].items():
            if rec.get('estimate'):continue
            if (now()-started).total_seconds()>1000:
                rec['estimateStatus']='deadline'
                continue
            try:
                time.sleep(.32)
                v=annual_kr(s,c,today)
                if v:rec['estimate']=v
                rec['estimateStatus']='ok' if v else 'no_forward_consensus'
            except Exception:rec['estimateStatus']='error'
    def overseas():
        from fpd.provider_fmp import fetch_annual_estimates
        # Fixed research panel gets first claim on the provider quota.
        used=old.get('fmpSupplement',0) if old.get('asOf')==batch else 0
        out['fmpSupplement']=used
        for c,rec in out['markets']['us'].items():
            if rec.get('estimate') and rec.get('institutions'):continue
            if (now()-started).total_seconds()>1000:
                rec.setdefault('estimateStatus','deadline')
                rec.setdefault('institutionStatus','deadline')
                continue
            time.sleep(.45)
            est,es,inst,ins=us_data(c,today,not rec.get('estimate'),not rec.get('institutions'))
            if not est and not rec.get('estimate'):
                est,rec['recheck']=check_us(c,today)
                if not est and es=='error':rec['otherSourceError']=True
            if not est and not rec.get('estimate') and os.getenv('FMP_API_KEY') and out['fmpSupplement']<20:
                out['fmpSupplement']+=1
                try:
                    rows=fetch_annual_estimates(c,retries=1)
                    eligible=[x for x in rows if x.get('periodEnd') and x['periodEnd']>=batch
                              and (x['eps']['avg'] is not None or x['revenue']['avg'] is not None)]
                    if eligible:
                        row=min(eligible,key=lambda x:x['periodEnd'])
                        est=dict(source='FMP',period=row['periodEnd'],eps=row['eps']['avg'],
                                 sales=row['revenue']['avg'],observed=now().isoformat())
                    else:es='no_forward_consensus'
                except Exception:pass
            if est:rec['estimate']=est
            if inst:rec['institutions']=inst
            rec['estimateStatus']='ok' if rec.get('estimate') else es
            rec['institutionStatus']='ok' if rec.get('institutions') else ins
    print('Candidates', {m:len(v) for m,v in lists.items()},'KR flow date',ds,flush=True)
    with ThreadPoolExecutor(2) as pool:
        task=pool.submit(overseas)
        out['annualAudit']=enrich(out['markets']['kr'],session,today,kis,timer,estimates,collect_flows)
        task.result()
    for m,rows in out['markets'].items():
        if set(rows)!=set(lists[m]) or any(x.get('flowStatus') in (None,'pending') or not x.get('estimateStatus') for x in rows.values()):
            raise RuntimeError('unaccounted candidates')
        out['stats'][m]=dict(total=len(rows),estimates=dict(Counter(r['estimateStatus'] for r in rows.values())),
            flows=dict(Counter(r['flow']['source'] if r.get('flow') else r['flowStatus'] for r in rows.values())),
            groups={group:sum(group in r['groups'] for r in rows.values()) for group in ('regular','gc15','trend')},
            holders=sum(bool(r.get('institutions')) for r in rows.values()))
    out['kis']={'status':kis.state,'calls':kis.calls}
    out['checked']=now().isoformat()
    print('Coverage',out['stats'],out['kis'],flush=True)
    if not any(r.get('estimate') for r in out['markets']['kr'].values()):
        raise RuntimeError('no KR forecasts; preserving previous file')
    OUT.parent.mkdir(exist_ok=True,parents=True)
    OUT.write_text(json.dumps(out,ensure_ascii=True,allow_nan=False,separators=(',',':'))+'\n',encoding='utf-8')
    if out['annualAudit']['calls'] and all(x.get('kisFY') in ('auth_error','error','api_error','schema','symbol_mismatch') for x in out['markets']['kr'].values()):
        raise RuntimeError('KIS annual validation failed')
    if kis.state not in ('authenticated','unused'):
        raise RuntimeError('KIS unavailable; check supplemental flow source')
    if any(not x['estimates'].get('ok') for x in out['stats'].values()):
        raise RuntimeError('missing forecast source')
    if any(not x.get('flow') for x in out['markets']['kr'].values()):
        print('::warning::Some KR investor data not verified')
if __name__=='__main__':
    run()
