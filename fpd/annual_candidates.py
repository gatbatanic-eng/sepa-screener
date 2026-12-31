"""Dated FY estimates. Keep analyst source, observation time and period separate."""
import calendar, csv, io, math, re, time
from collections import Counter
from datetime import date, datetime, timezone
import requests

def number(v):
    if isinstance(v,dict):v=v.get('raw')
    if isinstance(v,bool):return None
    try:
        n=float(str(v).strip().replace(',',''))
        return n if math.isfinite(n) else None
    except (ValueError,TypeError):return None

def stamp():
    return datetime.now(timezone.utc).isoformat()

def listing(session):
    url='https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/master/data/listing/krx/'+session+'.csv'
    r=requests.get(url,timeout=18)
    r.raise_for_status()
    result={}
    for row in csv.DictReader(io.StringIO(r.content.decode('utf-8-sig'))):
        suffix={'KOSPI':'KS','KOSDAQ':'KQ','KOSDAQ GLOBAL':'KQ'}.get(row['Market'])
        cap=number(row['Marcap'])
        if suffix and cap and cap>0:result[row['Code']]=(suffix,cap,row['Name'])
    return result

def parse_kis(obj,code,asof,name=''):
    if obj.get('rt_cd')!='0':return [],'api_error'
    dates=obj.get('output4') or []
    if not dates:return [],'empty'
    h=obj.get('output1') or {}
    if isinstance(h,list):h=h[0]
    symbol=str(h.get('sht_cd') or '').strip()
    if symbol not in (code,'A'+code):
        if symbol or not name or str(h.get('item_kor_nm','')).strip()!=name:return [],'symbol_mismatch'
    issue=datetime.strptime(h['estdate'].strip(),'%Y%m%d').date()
    if not 0<=(asof-issue).days<=180:return [],'stale'
    rows=obj.get('output2') or []
    if len(rows)!=6 or len(dates)!=5:return [],'schema'
    result=[]
    for j,d in enumerate(dates,1):
        hit=re.fullmatch(r'(\d{4})[.](\d{2})E',str(d.get('dt','')).strip())
        if not hit:continue
        y,m=map(int,hit.groups())
        end=date(y,m,calendar.monthrange(y,m)[1])
        if not asof<=end or y>asof.year+2:continue
        # Verified against three historical years. No EPS conversion inferred.
        s,o=[number(rows[i].get('data'+str(j))) for i in (0,2)]
        if s is None or s<=0:continue
        result.append(dict(source='KIS',period=end.isoformat(),sales=round(s*1e8),
                           op=round(o*1e8) if o is not None else None,
                           currency='KRW',issued=issue.isoformat(),observed=stamp()))
    return result,'ok' if result else 'no_valid_year'

def get_kis(k,code,asof,name):
    if k.state=='unused':k.login()
    if not k.token:return [],'auth_error'
    time.sleep(1.1)
    k.annual_calls+=1
    r=k.s.get('https://openapi.koreainvestment.com:9443/uapi/domestic-stock/v1/quotations/estimate-perform',
        params={'SHT_CD':code},headers={'authorization':'Bearer '+k.token,'appkey':k.key,'appsecret':k.secret,
        'custtype':'P','tr_id':'HHKST668300C0','Content-Type':'application/json; charset=utf-8'},
        timeout=9,allow_redirects=False)
    r.raise_for_status()
    return parse_kis(r.json(),code,asof,name)

def parse_yahoo(result,symbol,asof,kr=False,issuer=False):
    price=result.get('price') or {}
    if price.get('symbol')!=symbol:return [],'symbol_mismatch'
    if kr and price.get('currency')!='KRW':return [],'currency_mismatch'
    if issuer and (symbol!='LEN' or 'lennar' not in str(price.get('longName') or price.get('shortName')).lower()):
        return [],'issuer_mismatch'
    out={}
    modules=['earningsTrend'] if kr else ['earningsTrend','earningsTrendGaap','earningsTrendNonGaap']
    found=False
    for mod in modules:
        for item in (result.get(mod) or {}).get('trend') or []:
            if item.get('period') not in ('0y','+1y'):continue
            found=True
            try:end=date.fromisoformat(item['endDate'])
            except (ValueError,TypeError,KeyError):continue
            if end<asof or end.year>asof.year+2 or end in out:continue
            def avg(key):
                part=item.get(key) or {}
                if (number(part.get('numberOfAnalysts')) or 0)<1:return None
                if kr and part.get('currency') not in (None,'','KRW'):return None
                return number(part.get('avg'))
            eps=None if issuer else avg('earningsEstimate')
            sales=avg('revenueEstimate')
            if sales is not None and sales<=0:sales=None
            if eps is None and sales is None:continue
            if kr and sales is not None and sales<1e7:continue
            record=dict(source='Yahoo',period=end.isoformat(),eps=eps,sales=sales,observed=stamp())
            if kr:record['currency']='KRW'
            if issuer:record.update(issuerOnly=True,via='LEN',source='Yahoo (LEN)')
            if mod!='earningsTrend':record['basis']=mod[13:]
            out[end]=record
    return list(out.values()),'ok' if out else 'no_valid_year' if found else 'empty'

def yahoo(symbol,asof,kr=False,issuer=False):
    import yfinance as yf
    time.sleep(.6)
    modules=['price','earningsTrend']
    if not kr:modules.extend(['earningsTrendGaap','earningsTrendNonGaap'])
    # The flattened earnings_estimate omits endDate. Verify symbol and fiscal date.
    data=yf.Ticker(symbol)._analysis._fetch(modules)
    r=data['quoteSummary']['result'][0]
    return parse_yahoo(r,symbol,asof,kr,issuer)

def check_us(c,today):
    status={}
    for symbol in ([c.replace('.','-'),'LEN'] if c=='LEN.B' else [c.replace('.','-')]):
        # SEC CIK 920760 lists both LEN and LEN.B. Only consolidated revenue is shared.
        issuer=c=='LEN.B' and symbol=='LEN'
        try:rows,state=yahoo(symbol,today,issuer=issuer)
        except Exception:rows,state=[],'error'
        status[symbol]=state
        if rows:return min(rows,key=lambda r:r['period']),status
    return None,status

def check_sales(dated,cap=None):
    # Flag extreme scale changes; never guess a missing currency multiplier.
    for year,r in list(dated.items()):
        sales=r.get('sales')
        if r.get('source')!='Yahoo' or not sales:continue
        base=dated.get(str(int(year)-1),{}).get('sales')
        suspect=(base and base>0 and (sales*100<base or sales>base*100))
        if not base and cap and sales<cap/200:suspect=True
        if suspect:
            if r.get('eps') is None:
                del dated[year]
            else:
                dated[year]=dict(r,sales=None,salesStatus='scale_review')

def merge(rec,kr_rows,y_rows,today,cap=None):
    rows=[rec.get('estimate')]+kr_rows+y_rows+list(rec.get('annual',{}).values())
    dated={}
    for row in rows:
        if row and row['period']>=today.isoformat():dated.setdefault(row['period'][:4],row)
    check_sales(dated,cap)
    if dated:
        rec['estimate']=dated[min(dated)]
        rec['estimateStatus']='ok'
        rec['annual']={y:r for y,r in dated.items() if y!=min(dated)}
    else:
        rec.pop('estimate',None)
        rec.pop('annual',None)
        if any(rec.get(x) in ('error','deadline','api_error','auth_error','schema','symbol_mismatch','no_listing','currency_mismatch') for x in ['kisFY','yahooFY']):
            rec['estimateStatus']='error'
        elif any(rows):
            rec['estimateStatus']='scale_review'

def enrich(kr,session,today,kis,started,naver,flows):
    from concurrent.futures import ThreadPoolExecutor
    try:info=listing(session)
    except Exception:info={}
    kis.annual_calls=0
    krows,yrows={},{}
    def kis_worker():
        flows()
        for i,(c,rec) in enumerate(kr.items()):
            if time.monotonic()-started>991:
                rec['kisFY']='deadline'
                continue
            try:krows[c],rec['kisFY']=get_kis(kis,c,today,info.get(c,('','',''))[2])
            except Exception:rec['kisFY']='error'
            if (i+1) in (20,75,150,225,298):print('KIS annual',i+1,dict(Counter(r.get('kisFY') for r in kr.values())),flush=True)
    def yahoo_worker():
        for i,(c,rec) in enumerate(kr.items()):
            if i in (25,150):print('Yahoo annual',i,dict(Counter(r.get('yahooFY') for r in kr.values())),flush=True)
            if c not in info:
                rec['yahooFY']='no_listing'
                continue
            rec['under1T']=info[c][1]<1e12
            if time.monotonic()-started>991:
                rec['yahooFY']='deadline'
                continue
            try:yrows[c],rec['yahooFY']=yahoo(c+'.'+info[c][0],today,kr=True)
            except Exception:rec['yahooFY']='error'
    with ThreadPoolExecutor(3) as pool:
        tasks=[pool.submit(fn) for fn in (kis_worker,naver,yahoo_worker)]
        for task in tasks:task.result()
    for c,r in kr.items():
        merge(r,krows.get(c,[]),yrows.get(c,[]),today,info.get(c,(None,None))[1])
    fy=str(today.year+1)
    def fyrow(r):return r['estimate'] if r.get('estimate',{}).get('period','').startswith(fy) else r.get('annual',{}).get(fy)
    info={p:dict(Counter(r[p] for r in kr.values())) for p in ('kisFY','yahooFY')}
    info.update(year=fy,bySource=dict(Counter(fyrow(r)['source'] for r in kr.values() if fyrow(r))),calls=kis.annual_calls)
    print('Annual sources',info,flush=True)
    return info
