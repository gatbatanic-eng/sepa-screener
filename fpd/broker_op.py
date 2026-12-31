"""Parse annual operating income in KRW. A broker observation never overrides a panel value."""
from collections import Counter,defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import median
import json, re

SCALES={'억원':10**8,'십억원':10**9,'백만원':10**6,'천원':10**3,'조원':10**12,'KRWBN':10**9,'WBN':10**9,'KRWMN':10**6}
def compact(s):return re.sub(r'\s','',s).upper()
def amount(s):
    t=compact(s).replace('−','-')
    if t.startswith('(') and t.endswith(')'):t='-'+t[1:-1]
    if not re.fullmatch(r'[-+]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,3})?',t):return None
    return Decimal(t.replace(',',''))
def fy(s):
    m=re.fullmatch(r"\(?(?:20)?(2[2-9])(?:[./]12)?\(?([FEAP]?)\)?",compact(s))
    return (2000+int(m[1]),m[2]) if m else None
def parse_table(block,record):
    page,h,j,lines=block
    lns=dict(lines)
    header=lns.get(h,[])
    targets=[(x,s) for x,s in header if fy(s) in [(2027,'F'),(2027,'E')]]
    if len(targets)!=1:return
    tx,ts=targets[0]
    pos=tx+len(ts)
    years=[(x+len(s),fy(s)[0]) for x,s in header if fy(s)]
    prev=[x for x,y in years if y==2026 and x<pos]
    if not prev or pos-max(prev)<4:return
    step=pos-max(prev)
    if step>24:return
    # Match the two annual columns together, rejecting mixed or missing cells.
    def pair(row,kind):
        anchors=[x for x,s in row if compact(s) in kind and x<tx]
        if len(anchors)!=1:return
        anchor=anchors[0]
        nums=[(x+len(s),amount(s)) for x,s in row if x>anchor and amount(s)!=None]
        opts=[]
        for (a,u),(b,v) in zip(nums,nums[1:]):
            if abs(b-pos)<=min(4,step*.48) and abs(a-max(prev))<=min(4,step*.48) and abs((b-a)-step)<=3:opts.append((u,v,b))
        if len(opts)==1:return opts[0]
    row=lns.get(j,[])
    if any(compact(s) in ('컨센서스','컨센','영업이익률','기존','종전','이전','직전','변경','변동','증감','시장예상') for x,s in row):return
    pair_op=pair(row,['영업이익','영업손익','OP'])
    if not pair_op:return
    sales=[]
    for k,s in lines:
        if h<k<j:
            v=pair(s,['매출','매출액','순영업수익','SALES','REVENUE'])
            if v:sales.append(v)
    if not sales:return
    a,b,end=pair_op
    s1,s2,right=sales[0]
    if abs(end-right)>3 or s1<=0 or s2<=0 or b>s2 or a>s1 or abs(b)>5*s2:return
    units={compact(t) for k,line in lines for x,t in line if h-2<=k<=j and compact(t) in SCALES}
    if len(units)!=1:return
    unit=next(iter(units))
    scale=SCALES[unit]
    tag={compact(t) for k,line in lines for x,t in line if compact(t) in ['연결','별도','개별']}
    if not tag:tag=set(record.get('flags',[]))&{'연결','별도','개별'}
    scope=next(iter(tag)) if len(tag)==1 else '미표기'
    return dict(_step=int(scale*Decimal(10)**b.as_tuple().exponent),op=int(b*scale),sales=int(s2*scale),page=page,unit=unit,scope=scope)
def read_report(r,kr):
    if '증권' not in r.get('broker',''):return None,'nonBroker'
    if not r.get('symbol'):return None,'symbol'
    if not r.get('dates'):return None,'date'
    ds=r['dates']
    if ds[0]!=r['listed']:return None,'date'
    # Below the first income row the same heading is often reused for
    # margins and YoY growth. Never treat those percentages as amounts.
    tables={}
    for block in r['tables']:
        key=tuple(block[:2])
        if key not in tables or block[2]<tables[key][2]:tables[key]=block
    rows=[v for b in tables.values() if (v:=parse_table(b,r))]
    if not rows:return None,'layout'
    focus=kr.get('annual',{}).get('2027') or kr.get('estimate') or {}
    baseline=focus.get('sales')
    if baseline and not .2<=rows[0]['sales']/baseline<=5:return None,'scale'
    if not 10**8<=rows[0]['sales']<=10**15:return None,'scale'
    if len(rows)>1 and any(abs(v['op']-rows[0]['op'])>max(10**9,abs(rows[0]['op'])*.03) for v in rows[1:]):return None,'conflict'
    pick=min(rows,key=lambda v:(v['_step'],v['scope']=='미표기',v['page']))
    pick.pop('_step')
    scopes={r['scope'] for r in rows if r['scope']!='미표기'}
    if len(scopes)==1:pick['scope']=next(iter(scopes))
    elif len(scopes)>1:
        if len({r['op'] for r in rows})>1:return None,'scopeConflict'
        pick['scope']='미표기'
    explicit={(v['prior'],v['page']) for v in r.get('changes',[]) if v['op']==pick['op']}
    # The initial archive retained the last rows of Eugene's current/prior panel,
    # without its heading. Match this fixed template only when both annual lines are
    # present and FY27 current agrees exactly with the separate annual table in KRW bn.
    if not r.get('version') and r['broker']=='유진투자증권':
        for page,h,j,lines in tables.values():
            if page!=1 or not any(k==h and any(compact(t)=='십억원' for x,t in line) for k,line in lines):continue
            pairs={}
            for k,line in lines:
                if not h-3<=k<h:continue
                ts=[compact(t) for x,t in line]
                for i in range(len(ts)-3):
                    if ts[i]!='영업이익' or ts[i+1] not in ('(26E)','(26F)','(27E)','(27F)'):continue
                    if any(t not in ('-','−') for t in ts[i+4:]):continue
                    cur,old=map(amount,ts[i+2:i+4])
                    if cur is not None and old is not None:pairs[ts[i+1][1:3]]=(int(cur*10**9),int(old*10**9))
            if '26' in pairs and '27' in pairs and pairs['27'][0]==pick['op']:
                explicit.add((pairs['27'][1],page))
    if len(explicit)==1:pick['printedPrior'],pick['page']=next(iter(explicit))
    return dict(**pick,broker=r['broker'],published=ds[0],listed=r['listed'],url=r['url'],observed=r['seen'],nid=r.get('nid'),method='pdf'), 'ok'

def normalize(s):
    return re.sub(r'\s+','',s).replace('유진증권','유진투자증권').replace('한화증권','한화투자증권')
def combine(items,asof):
    # Deduplicate broker-day releases. Conflicting same-day values are not ordered.
    by_day=defaultdict(list)
    for row in items:
        row=dict(row,broker=normalize(row['broker']))
        if row['published']<=asof:by_day[(row['broker'],row['published'])].append(row)
    prev={}
    history=[]
    conflicts=0
    for (broker,dt),group in sorted(by_day.items(),key=lambda x:(x[0][1],x[0][0])):
        reviewed=[q for q in group if q['method']=='review']
        rows=reviewed or group
        if len(set(q['op'] for q in rows))>1:
            conflicts+=1
            prev.pop(broker,None)
            continue
        rec=dict(rows[0])
        last=prev.get(broker)
        comparable=last and last['scope']==rec['scope'] and rec['scope'] in ('연결','별도','개별')
        if rec.get('printedPrior') is not None or comparable:
            # The report's own previous FY27 forecast outranks an older collected issue.
            ref=rec['printedPrior'] if rec.get('printedPrior') is not None else last['op']
            rec['prior']=ref
            if comparable and ref==last['op']:rec['priorDate']=last['published']
            rec['comparison']='printed' if rec.get('printedPrior') is not None else 'observed'
            rec['delta']=rec['op']-ref
            rec['direction']='up' if rec['delta']>0 else 'down' if rec['delta']<0 else 'flat'
            if ref>0:rec['pct']=round(100*rec['delta']/ref,2)
        prev[broker]=rec
        history.append(rec)
    return history,conflicts

def build(data,db,reviewed,audit):
    kr=data['markets']['kr']
    asof=data['asOf']
    stats=Counter()
    candidates=defaultdict(list)
    for rec in db.values():
        c=rec['code']
        if c not in kr:continue
        item,reason=read_report(rec,kr[c])
        stats[reason]+=1
        if item:candidates[c].append(item)
    for verified in reviewed:
        if verified['code'] in kr:
            candidates[verified['code']].append({k:v for k,v in verified.items() if k!='code'})
    result=dict(schema=1,orders=False,asOf=asof,checked=audit['checked'],year=2027,collection=audit['stats'],symbols={})
    for c,observations in sorted(candidates.items()):
        history,clashes=combine(observations,asof)
        stats['sameDayConflicts']+=clashes
        if not history:continue
        for row in history:
            row['fresh']=0<=(date.fromisoformat(asof)-date.fromisoformat(row['published'])).days<=180 and asof<='2027-12-31'
            stats[row.get('direction','base')]+=1
        result['symbols'][c]=history
    result['audit']=dict(stats)
    return result

def publish(root,db):
    public=root/'docs/data/fundamentals'
    base=root/'research/fundamentals/broker'
    data=json.loads((public/'candidates.json').read_bytes())
    reviewed=json.loads((base/'reviewed.json').read_bytes())
    audit=json.loads((base/'audit.json').read_bytes())
    feed=build(data,db,reviewed,audit)
    print('Broker observations',len(feed['symbols']),feed['audit'],flush=True)
    (public/'broker_op_2027.json').write_text(json.dumps(feed,separators=(',',':'),ensure_ascii=False,allow_nan=False)+'\n',encoding='utf8')
