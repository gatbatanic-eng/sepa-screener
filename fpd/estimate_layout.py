"""One-off, read-only schema validation. Print layout, never raw KIS data."""
from fpd.ge_priority import *
from bs4 import BeautifulSoup
def inspect_layout():
    k=Kis()
    k.login()
    print('KIS estimate authorization',k.state,flush=True)
    for c in ['005930','000660','265520','010130','030190','089860','073190']:
        time.sleep(1.1)
        a=k.s.get(KIS+'/uapi/domestic-stock/v1/quotations/estimate-perform',
            params={'SHT_CD':c},headers={'authorization':'Bearer '+k.token,'appkey':k.key,'appsecret':k.secret,'custtype':'P','tr_id':'HHKST668300C0','Content-Type':'application/json; charset=utf-8'},timeout=12,allow_redirects=False).json()
        o=a.get('output1') or {}
        if isinstance(o,list):o=o[0]
        print('Layout',c,a.get('rt_cd'),str(a.get('msg_cd'))[:12],o.get('sht_cd')==c,str(o.get('estdate'))[:12],[str(x.get('dt'))[:15] for x in a.get('output4') or []],flush=True)
        if c not in ['005930','265520','010130']:continue
        p=requests.get('https://m.stock.naver.com/api/stock/'+c+'/finance/annual',headers=HEAD,timeout=10).json()['financeInfo']
        if not p:continue
        print('NAV periods',[(t['key'],t.get('isConsensus')) for t in p['trTitleList']])
        for nm in ['output2','output3']:
            mat=a.get(nm) or []
            for i,x in enumerate(mat):
                vals=[str(x.get('data'+str(j)) or '').strip() for j in range(1,6)]
                if c=='005930':print(nm,i,[(v if re.fullmatch(r'[가-힣a-zA-Z /()%.]+',v) else '#' if number(v) is not None else '_') for v in vals])
                for j,v in enumerate(vals):
                    n=number(v)
                    if not n or abs(n)<10:continue
                    matches=[(row['title'],dt,int(m)) for row in p['rowList'] if row['title'] in ['매출액','영업이익','EPS','당기순이익','BPS'] for dt,entry in row['columns'].items() if isinstance(entry,dict) and number(entry.get('value')) for m in (1,10,100,1000) if abs(n/m/number(entry['value'])-1)<.003]
                    if matches:print('matched',nm,i,j+1,matches[:3])
    for url in ['https://comp.fnguide.com/SVO2/ASP/SVD_Main.asp?pGB=1&gicode=A005930','https://finance.naver.com/item/main.naver?code=005930','https://m.stock.naver.com/api/stock/005930/finance/annual','https://stockanalysis.com/stocks/btcs/forecast/','https://api.nasdaq.com/api/analyst/BTCS/earnings-forecast']:
        try:
            r=requests.get(url,headers={'User-Agent':'Mozilla/5.0','Accept':'*/*'},timeout=10)
            print('Source',url,r.status_code,len(r.content))
            if 'nasdaq' in url:
                a=r.json().get('data') or {}
                print(list(a.keys()),str(a.get('yearlyForecast'))[:380])
            elif 'finance/annual' not in url:
                for t in BeautifulSoup(r.content,'html.parser').select('table'):
                    s=' '.join(t.stripped_strings)
                    if '영업이익' in s or 'EPS' in s or 'Fiscal Year' in s:print('table',t.get('id'),s[:260])
        except Exception as e:print(type(e).__name__)
if __name__=='__main__':
    try:inspect_layout()
    except Exception as e:print('check failed',type(e).__name__)
