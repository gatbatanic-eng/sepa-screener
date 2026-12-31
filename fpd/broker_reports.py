"""Public broker research. Retain filing metadata and numeric table cells only.
No API credentials, no PDF storage, no retroactive signal changes.
"""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
import hashlib, json, re, subprocess, time, unicodedata
from urllib.parse import urlparse, parse_qs
import requests
from bs4 import BeautifulSoup

ROOT=Path(__file__).resolve().parents[1]
PUBLIC=ROOT/'docs/data/fundamentals'
BASE=ROOT/'research/fundamentals/broker'
NOW=lambda:datetime.now(timezone.utc)
URL='https://finance.naver.com/research/company_list.naver'
LINK=re.compile(r'https://stock\.pstatic\.net/stock-research/company/[A-Za-z0-9_./-]+[.]pdf',re.I)
HEAD={'User-Agent':'Mozilla/5.0','Referer':URL}
unit=r'십억\s*원|백만\s*원|천억\s*원|억\s*원|천\s*원|조\s*원|KRW\s*(?:bn|mn|bil)|Wbn'
label=r'영업\s*(?:이익률?|손익|손실)|매출액?|순영업수익|연결|별도|개별|지배|당사|컨센서스|컨센|시장예상|합의|기존|변경|종전|신규|수정|직전|이전|변동|증감|잠정|전망|예상|추정|확정|결산|단위|자료|IFRS|GAAP|OPM?|EBITDA|EPS|YoY|QoQ|Net income|Revenue|Sales|Forecast|FY'
date_pat=r"(?<!\d)(20\d{2})\s*[./년-]\s*(\d{1,2})\s*[./월-]\s*(\d{1,2})(?!\d)"
def dates(s):
    out=[]
    for m in re.finditer(date_pat,s):
        try:out.append(date(*map(int,m.groups())).isoformat())
        except ValueError:pass
    return list(dict.fromkeys(out))
def listings(s,c,today,debug=False):
    time.sleep(.35)
    res=s.get(URL,params={'searchType':'itemCode','itemCode':c},headers=HEAD,timeout=12)
    res.raise_for_status()
    raw=res.content
    try:html=raw.decode('utf8')
    except UnicodeDecodeError:html=raw.decode('cp949','replace')
    doc=BeautifulSoup(html,'html.parser')
    items=[]
    seen=set()
    for row in doc.select('tr'):
        cols=row.find_all('td',recursive=False)
        if len(cols)<5:continue
        a=row.select_one('a[href*="code="]')
        pdf=row.select_one('td.file a[href]') or row.select_one('a[href*=".pdf"]')
        if not a or not pdf:continue
        code=parse_qs(urlparse(a['href']).query).get('code',[''])[0]
        if code!=c:continue
        url=pdf['href'].replace('http://','https://',1)
        if not LINK.fullmatch(url) or '..' in url or url in seen:continue
        seen.add(url)
        text=[td.get_text(' ',strip=True) for td in cols]
        dt=next((t for t in text if re.fullmatch(r'(?:20)?\d\d[.]\d\d[.]\d\d',t)),None)
        if not dt:continue
        published=date.fromisoformat(('20' if len(dt)==8 else '')+dt.replace('.','-'))
        if not 0<=(today-published).days<=365:continue
        broker=text[2].strip()
        if not re.fullmatch(r'[\w가-힣&+ .·()-]{1,32}',broker):continue
        items.append(dict(code=c,broker=broker,listed=published.isoformat(),url=url))
    if debug:
        x=doc.select_one('td.file a')
        print('List check',c,len(raw),len(doc.select('td.file')),len(items),urlparse(x['href']).hostname if x else '-',flush=True)
    return items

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
def evidence(raw,c,listed):
    p=subprocess.run(['pdftotext','-layout','-f','1','-l','3','-enc','UTF-8','-','-'],input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=15,check=True)
    pages=unicodedata.normalize('NFKC',p.stdout.decode('utf8','replace')).split('\f')[:3]
    first=pages[0]
    symbol=bool(re.search(r'(?<!\d)'+re.escape(c)+r'(?!\d)',first))
    available=date.fromisoformat(listed)
    matched=[d for d in dates(first[:3000]) if 0<=(available-date.fromisoformat(d)).days<=10]
    record={'sha256':hashlib.sha256(raw).hexdigest(),'symbol':symbol,'dates':matched,'tables':[]}
    for page,body in enumerate(pages,1):
        lines=body.splitlines()
        for j,l in enumerate(lines):
            if not re.search(r'영업\s*(?:이익|손익)|\bOP\b',l) or re.search(r'영업\s*이익률',l):continue
            if not re.search(r'\d',l):continue
            # Record compact evidence only near a multi-year table.
            for h in range(j-1,max(-1,j-13),-1):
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
            if len(record['tables'])>=5:return record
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
    s=requests.Session()
    months=set()
    stats=Counter()
    order=sorted(kr,key=lambda c:(not kr[c].get('under1T'),not kr[c].get('estimate'),'regular' not in kr[c]['groups']))
    queue=defaultdict(list)
    for i,c in enumerate(order):
        if time.monotonic()-started>390:break
        if not re.fullmatch('[A-Z0-9]{6}',c):continue
        try:items=listings(s,c,today,i<3)
        except Exception as e:
            stats['listError']+=1
            continue
        stats['lists']+=1
        if items:stats['withPDF']+=1
        for r in items:
            key=hashlib.sha256((c+r['url']).encode()).hexdigest()[:24]
            if key not in db:queue[c].append((key,r))
        if i==9 and not queue and not db:raise RuntimeError('no usable links in sample')
        if (i+1)%100==0:print('Lists',i+1,dict(stats),flush=True)
    work=sorted([(i,c,k,v) for c in order for i,(k,v) in enumerate(queue[c])],key=lambda z:(not kr[z[1]].get('under1T'),z[0],order.index(z[1])))
    print('PDF queue',len(work),dict(stats),flush=True)
    last=0
    for i,(_,c,k,r) in enumerate(work[:720]):
        if time.monotonic()-started>855:break
        time.sleep(max(0,.4-(time.monotonic()-last)))
        last=time.monotonic()
        try:
            raw=pdf(s,r['url'])
            obj=evidence(raw,c,r['listed'])
            db[k]=dict(**r,**obj,seen=NOW().isoformat())
            months.add(r['listed'][:7])
            stats['parsed']+=1
            if obj['tables']:stats['tables']+=1
            if obj['symbol']:stats['symbol']+=1
            if obj['dates']:stats['dated']+=1
            if stats['tables']<=2 and obj['tables']:print('Cells',c,r['broker'],r['listed'],str(obj['tables'][0])[:900],flush=True)
        except Exception as e:stats['pdfError']+=1
        if (i+1)%50==0:print('Reports',i+1,dict(stats),flush=True)
    if not stats['lists'] or (work and not stats['parsed']):raise RuntimeError('no usable report source')
    store_db(db,months)
    stats['queued']=len(work)
    stats['unprocessed']=len(work)-stats['parsed']-stats['pdfError']
    print('Report audit',dict(stats),'archives',len(db),flush=True)
    (BASE/'audit.json').write_text(json.dumps(dict(asOf=today.isoformat(),checked=NOW().isoformat(),stats=stats),separators=(',',':'))+'\n')
if __name__=='__main__':run()
