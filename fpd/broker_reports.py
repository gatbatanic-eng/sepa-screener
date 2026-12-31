"""Public broker research. Retain filing metadata and numeric table cells only.
No API credentials, no PDF storage, no retroactive signal changes.
"""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
import hashlib, json, re, subprocess, time, unicodedata, threading
from urllib.parse import urlparse
import requests

ROOT=Path(__file__).resolve().parents[1]
PUBLIC=ROOT/'docs/data/fundamentals'
BASE=ROOT/'research/fundamentals/broker'
NOW=lambda:datetime.now(timezone.utc)
URL='https://stock.naver.com/api/stockSecurity/researches/v2/company'
LINK=re.compile(r'https://(?:stock|ssl|file|files-scs|stock-research)\.pstatic\.net/[A-Za-z0-9_%+()./-]+[.]pdf',re.I)
HEAD={'User-Agent':'Mozilla/5.0','Referer':'https://stock.naver.com/research','Accept':'application/json,*/*'}
unit=r'십억\s*원|백만\s*원|천억\s*원|억\s*원|천\s*원|조\s*원|KRW\s*(?:bn|mn|bil)|Wbn'
label=r'영업\s*(?:이익률?|손익|손실)|매출액?|순영업수익|연결|별도|개별|지배|당사|컨센서스|컨센|시장예상|합의|기존|변경|종전|신규|수정|직전|이전|변동|증감|잠정|전망|예상|추정|확정|결산|단위|자료|IFRS|GAAP|OPM?|EBITDA|EPS|YoY|QoQ|Net income|Revenue|Sales|Forecast|FY'
date_pat=r"(?<!\d)(20\d{2})\s*[./년-]\s*(\d{1,2})\s*[./월-]\s*(\d{1,2})(?!\d)"
def dates(s):
    out=[]
    for m in re.finditer(date_pat,s):
        try:out.append(date(*map(int,m.groups())).isoformat())
        except ValueError:pass
    return list(dict.fromkeys(out))
def get_json(s,url,params=None):
    r=s.get(url,params=params,headers=HEAD,timeout=(4,10),allow_redirects=False)
    r.raise_for_status()
    return r.json()
def listings(s,c,today,debug=False):
    time.sleep(.25)
    raw=get_json(s,URL,{'index':0,'size':25,'itemCodes':c})
    result=[]
    for item in raw['items']:
        if str(item.get('itemCode'))!=c:continue
        nid=str(item.get('nid',''))
        broker=str(item.get('brokerName','')).strip()
        day=re.sub('[^0-9]','',str(item.get('writeDate','')))[:8]
        if not re.fullmatch(r'\d{1,18}',nid) or not re.fullmatch(r'[\w가-힣&+ .·()-]{1,45}',broker) or len(day)!=8:continue
        listed=datetime.strptime(day,'%Y%m%d').date()
        if 0<=(today-listed).days<=365:
            result.append(dict(code=c,nid=nid,listed=listed.isoformat(),broker=broker))
    return result

def attachment(s,r,debug=False):
    item=get_json(s,URL+'/'+r['nid'])
    if str(item.get('itemCode'))!=r['code'] or str(item['nid'])!=r['nid'] or item.get('brokerName','').strip()!=r['broker']:
        raise ValueError('wrong company')
    url=str(item.get('attachUrl') or '').replace('http://','https://',1)
    if not LINK.fullmatch(url) or '..' in url:raise ValueError('attachment')
    return url

def pdf(s,url):
    if not LINK.fullmatch(url) or '..' in url:raise ValueError('domain')
    with s.get(url,headers=HEAD,timeout=(5,14),stream=True,allow_redirects=False) as res:
        if res.status_code!=200:raise ValueError('response')
        raw=bytearray()
        for block in res.iter_content(65536):
            raw.extend(block)
            if len(raw)>14000000:raise ValueError('size')
    if not raw.startswith(b'%PDF'):raise ValueError('not PDF')
    return raw

def tokens(line):
    # Keep horizontal offsets for amount/year alignment. Discard prose.
    pat=r'(?:'+unit+'|'+label+r'|(?<![a-zA-Z])(?:\(?[-+−]?\d[\d,.]*(?:[/]\d+)?(?:\s?\(?[EFAPefap]\)?)?%?\)?|[1-4]Q\d\d[EF]?|[−-]{1,2}|흑전|적전|적지|흑지|N/A|n/a|[EF]))'
    return [(m.start(),m.group().strip()) for m in re.finditer(pat,line)]

def changes(body,page):
    """Explicit old/new pairs only. Require a second, matching annual estimate before use."""
    from fpd.broker_op import amount,SCALES
    out=[]
    lines=body.splitlines()
    def add(i,now,old):
        if now is None or old is None:return
        units={re.sub(r'\s','',t) for t in re.findall(unit,'\n'.join(lines[max(0,i-9):i+1]))}
        if len(units)!=1:return
        scale=SCALES.get(next(iter(units)))
        if scale:out.append(dict(page=page,op=int(now*scale),prior=int(old*scale)))
    num=r'(\(?[-−+]?\d[\d,]*(?:\.\d+)?\)?)'
    for i,line in enumerate(lines):
        if not re.search(r'영업\s*이익',line):continue
        context=' '.join(lines[max(0,i-7):i])
        match=re.search(r'영업\s*이익\s*\(\s*(?:20)?27[FE]\s*\)\s+'+num+r'\s+'+num+r'(?=\s|$)',line)
        if match and re.search(r'현재\s+직전\s+변동',context):
            add(i,amount(match[1]),amount(match[2]))
        # The first two year pairs must be old 26/27 and new 26/27, in that order.
        if not re.search(r'(?:수정|변경)\s*전\s+(?:수정|변경)\s*후\s+(?:변동|증감)',context):continue
        if not re.search(r'(?:2026[EF]\s+2027[EF]\s+){2}2026[EF]\s+2027[EF]',context):continue
        match=re.search(r'영업\s*이익'+(r'\s+'+num)*4+r'(?=\s|$)',line)
        if match:add(i,amount(match[4]),amount(match[2]))
    return out[:4]

def evidence(raw,c,listed):
    p=subprocess.run(['pdftotext','-layout','-f','1','-l','3','-enc','UTF-8','-','-'],input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=15,check=True)
    pages=unicodedata.normalize('NFKC',p.stdout.decode('utf8','replace')).split('\f')[:3]
    first=pages[0]
    symbol=bool(re.search(r'(?<!\d)'+re.escape(c)+r'(?!\d)',first))
    available=date.fromisoformat(listed)
    matched=[d for d in dates(first[:3000]) if 0<=(available-date.fromisoformat(d)).days<=10]
    flags=[t for t in ('연결','별도','개별') if re.search(r'(?:IFRS[ -]*|K-IFRS[ -]*|재무정보\s*\(?)'+t+r'|'+t+r'\s*(?:기준|매출액|영업이익|재무제표)',first,re.I)]
    record={'version':2,'flags':flags,'sha256':hashlib.sha256(raw).hexdigest(),'symbol':symbol,'dates':matched,'tables':[]}
    record['changes']=[m for i,page in enumerate(pages,1) for m in changes(page,i)]
    for page,body in enumerate(pages,1):
        lines=body.splitlines()
        for j,l in enumerate(lines):
            if not re.search(r'영업\s*(?:이익|손익)|\bOP\b',l) or re.search(r'영업\s*이익률',l):continue
            if not re.search(r'\d',l):continue
            # Record compact evidence only near a multi-year table.
            for h in range(j-1,max(-1,j-20),-1):
                header=lines[h]
                if not re.search(r"(?<!\d)(?:20)?2[7-9](?:[./]12)?\s?\(?[EeFf]",header):continue
                if len(re.findall(r"(?<!\d)(?:20)?2[2-9](?!\d)",header))<2:continue
                section=lines[max(0,h-3):j+1]
                signals=[]
                for k,s in enumerate(section):
                    if k==len(section)-1 or k==len(section)-1-j+h or re.search(unit+'|연결|별도|개별|컨센|매출|IFRS|종전|변경|기존|영업이익',s,re.I):
                        if k in (len(section)-1,len(section)-1-j+h) or re.search(r'매출|영업이익',s):
                            t=tokens(s)
                        else:t=[(m.start(),m.group()) for m in re.finditer(unit+'|'+label,s)]
                        if t:signals.append([j+1-len(section)+k,t[:45]])
                record['tables'].append([page,h,j,signals])
                break
            if len(record['tables'])>=7:return record
    return record

def read_db():
    rows={}
    for path in sorted(BASE.glob('20??-??.json')):
        rows.update(json.loads(path.read_text(encoding='utf8')))
    return rows
def store_db(db,months):
    BASE.mkdir(parents=True,exist_ok=True)
    for month in months:
        (BASE/(month+'.json')).write_text(json.dumps({k:v for k,v in sorted(db.items()) if v['listed'][:7]==month},ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf8')

def run():
    started=time.monotonic()
    today=(NOW()+timedelta(hours=9)).date()
    data=json.loads((PUBLIC/'candidates.json').read_bytes())
    if data['orders'] is not False or not 0<=(today-date.fromisoformat(data['asOf'])).days<=1:raise RuntimeError('stale candidate feed')
    kr=data['markets']['kr']
    db=read_db()
    months=set()
    BASE.mkdir(parents=True,exist_ok=True)
    stats=Counter()
    failed=[]
    order=sorted(kr,key=lambda c:(not kr[c].get('under1T'),not kr[c].get('estimate'),'regular' not in kr[c]['groups']))
    queue=defaultdict(list)
    def lookup(item):
        i,c=item
        if time.monotonic()-started>380 or not re.fullmatch('[A-Z0-9]{6}',c):return None
        if not hasattr(indexer,'session'):indexer.session=requests.Session()
        try:return listings(indexer.session,c,today,i<3)
        except Exception as e:
            if i<3:print('List error',type(e).__name__,getattr(getattr(e,'response',None),'status_code',None),flush=True)
            return None
    indexer=threading.local()
    with ThreadPoolExecutor(max_workers=2) as pool:
        for start in range(0,len(order),10):
            for (i,c),items in zip(enumerate(order[start:start+10],start),pool.map(lookup,enumerate(order[start:start+10],start))):
                if items is None:
                    stats['listError']+=1
                    if stats['listError']>=12 and not stats['lists']:raise RuntimeError('list source unavailable')
                    continue
                stats['lists']+=1
                if items:stats['withPDF']+=1
                for r in items:
                    key=hashlib.sha256((c+r['nid']).encode()).hexdigest()[:24]
                    if key not in db:queue[c].append((key,r))
                if i==19 and not queue and not db:raise RuntimeError('no usable links in sample')
                if (i+1)%100==0:print('Lists',i+1,dict(stats),flush=True)
    work=sorted([(i,c,k,v) for c in order for i,(k,v) in enumerate(queue[c])],key=lambda z:(not kr[z[1]].get('under1T'),z[0],order.index(z[1])))
    print('PDF queue',len(work),dict(stats),flush=True)
    worker=threading.local()
    def parse(item):
        i,(_,c,k,r)=item
        if time.monotonic()-started>840:return None
        if not hasattr(worker,'session'):worker.session=requests.Session()
        s=worker.session
        try:
            time.sleep(.38)
            r['url']=attachment(s,r,i<3)
            raw=pdf(s,r['url'])
            obj=evidence(raw,c,r['listed'])
            return dict(**r,**obj,seen=NOW().isoformat())
        except Exception as e:
            if i<4:print('Parse error',type(e).__name__,str(e)[:90],flush=True)
            return {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for offset in range(0,min(810,len(work)),15):
            if time.monotonic()-started>840:break
            batch=list(enumerate(work[offset:offset+15],offset))
            for (i,(_,c,k,r)),obj in zip(batch,pool.map(parse,batch)):
                if obj is None:continue
                if not obj:
                    stats['pdfError']+=1
                    failed.append([r['code'],r['nid']])
                    continue
                db[k]=obj
                months.add(r['listed'][:7])
                stats['parsed']+=1
                if obj['tables']:stats['tables']+=1
                if obj['symbol']:stats['symbol']+=1
                if obj['dates']:stats['dated']+=1
            if offset%75==0:print('Reports',offset+len(batch),dict(stats),flush=True)
            if stats['pdfError']>=15 and not stats['parsed'] and not db:raise RuntimeError('invalid PDF responses')
    if stats['lists']<len(kr)*.9 or (not db and not stats['parsed']):raise RuntimeError('no usable report source')
    store_db(db,months)
    stats['queued']=len(work)
    stats['unprocessed']=len(work)-stats['parsed']-stats['pdfError']
    print('Report audit',dict(stats),'archives',len(db),flush=True)
    (BASE/'audit.json').write_text(json.dumps(dict(asOf=today.isoformat(),checked=NOW().isoformat(),stats=stats,failed=failed),separators=(',',':'))+'\n')
    from fpd.broker_op import publish
    publish(ROOT,db)
if __name__=='__main__':run()
