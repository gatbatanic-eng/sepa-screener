"""Observation only. Never serialize source quotes or investor quantities."""
import datetime as dt
import re, time, json, http.client, os
from urllib.parse import urlencode
WINDOWS=(5,20,60,120,200)
def integer(x):
    return int(x) if re.fullmatch(r'-?\d+',str(x)) else None
def percent(a,b):
    return round(100*(a/b-1),2) if a is not None and b and b>0 else None
def stats(rows,day):
    out={}
    if not rows or rows[0].get('stck_bsop_date')!=day:return out
    ds=[x.get('stck_bsop_date','') for x in rows]
    if not all(ds) or ds!=sorted(set(ds),reverse=True):return out
    for alias,key in [('v','acml_vol'),('a','acml_tr_pbmn')]:
        values=[integer(r.get(key)) for r in rows[:21]]
        if values[0] is None or values[0]<0:continue
        out[alias]=[percent(values[0],sum(values[1:n+1])/n)
                    if len(values)>n and all(v is not None and v>=0 for v in values[1:n+1])
                    else None for n in (1,5,20)]
    closes=[integer(r.get('stck_clpr')) for r in rows]
    out['ma']=[]
    for n in WINDOWS:
        xs=closes[:n]
        if len(xs)!=n or not all(x and x>0 for x in xs):out['ma'].append(None);continue
        avg=sum(xs)/n
        out['ma'].append([round(avg,2),percent(xs[0],avg)])
    return out
def directions(rows,dates):
    out={}
    for alias,key in [('f','frgn_ntby_qty'),('i','orgn_ntby_qty')]:
        xs=[integer(r.get(key)) for r in rows[:5]]
        ds=[r.get('stck_bsop_date') for r in rows[:5]]
        vals=[]
        for n in (1,3,5):
            if len(xs)<n or len(dates)<n or ds[:n]!=dates[:n] or None in xs[:n]:
                vals.append(None)
            else:
                value=sum(xs[:n])
                vals.append((value>0)-(value<0))
        out[alias]=vals
    return out
def collect(quote,c,day,dates,mode):
    out={}
    if mode!='reuse':
        bars=[]
        end=dt.datetime.strptime(day,'%Y%m%d').date()
        for page in range(3):
            try:
                items=quote('inquire-daily-itemchartprice','FHKST03010100',dict(FID_COND_MRKT_DIV_CODE='J',FID_INPUT_ISCD=c,FID_INPUT_DATE_1=(end-dt.timedelta(days=400)).strftime('%Y%m%d'),FID_INPUT_DATE_2=end.strftime('%Y%m%d'),FID_PERIOD_DIV_CODE='D',FID_ORG_ADJ_PRC='0'),'output2')
                valid=[r for r in items if r.get('stck_bsop_date') and r['stck_bsop_date']<=end.strftime('%Y%m%d')]
                if not valid:break
                bars.extend(valid)
                if len(bars)>=200 or len(valid)<100:break
                end=dt.datetime.strptime(valid[-1]['stck_bsop_date'],'%Y%m%d').date()-dt.timedelta(days=1)
            except (Exception,SystemExit):break
        out=stats(bars,day)
    try:
        rows=quote('inquire-investor','FHKST01010900',dict(FID_COND_MRKT_DIV_CODE='J',FID_INPUT_ISCD=c))
        out.update(directions(rows,dates))
    except (Exception,SystemExit):pass
    return out

def fetch(host,path):
    conn=http.client.HTTPSConnection(host,timeout=10)
    try:
        conn.request('GET',path,headers={'User-Agent':'GoldenCode/1.0'})
        resp=conn.getresponse()
        if resp.status!=200:raise ValueError()
        return json.loads(resp.read(5000000))
    finally:conn.close()
def category(title):
    for pattern,kind in [('정정|해지|철회|취소|번복','정정·변경'),('전환사채|유상증자|신주인수권|거래정지|불성실','자본·거래 유의'),('공급계약|판매계약|수주','계약·수주'),('영업실적|영업이익|매출액|잠정실적|사업보고서|분기보고서|반기보고서','실적·보고서'),('시설투자|신공장|증설','투자·증설'),('허가|승인|임상','허가·임상'),('자기주식|자사주|배당','주주환원')]:
        if re.search(pattern,title):return kind
    return '기타'
def articles(tree,name,day):
    if isinstance(tree,list):
        for x in tree:yield from articles(x,name,day)
    if not isinstance(tree,dict):return
    stamp=re.sub(r'\D','',str(tree.get('datetime') or tree.get('dateTime') or tree.get('publishedAt') or tree.get('publishDate') or ''))
    title=re.sub(r'\s+','',str(tree.get('titleFull') or tree.get('title') or ''))
    office=str(tree.get('officeId','')); article=str(tree.get('articleId',''))
    if (stamp[:8]==day and re.fullmatch(r'\d{3}',office) and re.fullmatch(r'\d+',article)
        and len(name)>=2 and name in title):
        yield (category(title),office,article)
    for x in tree.values():
        if isinstance(x,(dict,list)):yield from articles(x,name,day)
def evidence(s,codes,seconds):
    key=os.environ.pop('DART_API_KEY','').strip()
    day=s['session']
    records={}
    complete=False
    if key:
        try:
            for i in range(1,51):
                p=fetch('opendart.fss.or.kr','/api/list.json?'+urlencode(dict(crtfc_key=key,bgn_de=day,end_de=day,page_count=100,page_no=i)))
                if p.get('status')=='013' and i==1:complete=True;break
                if p.get('status')!='000':break
                for row in p['list']:
                    c=row.get('stock_code')
                    receipt=row.get('rcept_no','')
                    if c in s['ranking'] and row.get('rcept_dt')==day and re.fullmatch(r'\d{14}',receipt):
                        records.setdefault(c,[]).append((category(row.get('report_nm') or ''),receipt))
                if i>=int(p['total_page']):complete=True;break
                time.sleep(.4)
        except Exception:pass
    s['dartComplete']=complete
    for c,rows in records.items():
        rows.sort(key=lambda x:(x[0] not in ('정정·변경','자본·거래 유의'),x[0]=='기타'))
        s['metrics'].setdefault(c,{})['d']=rows[:3]
    end=time.monotonic()+seconds
    errors=0
    for c in codes:
        if time.monotonic()>end or errors>=3:break
        try:
            r=fetch('m.stock.naver.com',f'/api/news/stock/{c}?pageSize=30&page=1')
            if not isinstance(r,list):raise ValueError()
            found=list(dict.fromkeys(articles(r,re.sub(r'\s+','',s['names'][c]),day)))
            found.sort(key=lambda x:x[0]=='기타')
            s['metrics'].setdefault(c,{})['n']=found[:2]
            errors=0
        except Exception:errors+=1
        time.sleep(1.1)
