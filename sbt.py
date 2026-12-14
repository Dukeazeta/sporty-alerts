"""SportyBet slip tools: pull fixtures in a time window, match to FotMob form, score options, book, flex odds.
Usage: python3 sbt.py scan "2026-11-16 23:00" "2026-11-17 06:00" [workdir]
"""
import json,re,unicodedata,time,subprocess,os,math,glob,sys,concurrent.futures as cf
UA='User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130 Safari/537.36'
SH=['-H',UA,'-H','Accept: application/json','-H','clientid: web','-H','operid: 2','-H','platform: web','-H','Referer: https://www.sportybet.com/ng/']
PH=SH+['-H','Content-Type: application/json','-H','Origin: https://www.sportybet.com']
def curl(url,out=None,extra=()):
    a=['curl','-s','--compressed','-m','40',url,*SH,*extra]
    if out: a+=['-o',out]
    return subprocess.run(a,capture_output=True,text=True).stdout
def norm(s):
    s=unicodedata.normalize('NFKD',s).encode('ascii','ignore').decode().lower()
    s=re.sub(r'\b(fc|cf|cd|ud|sc|ac|as|us|if|ik|afc|calcio|club|w|wfc|lfc|women|dff|dfk|fk|sd|ca|ladies|cdf|cs|csd|asd|ss|pae|u21|u20|u23|u19)\b','',s)
    return [w for w in re.sub(r'[^a-z0-9 ]',' ',s).split() if len(w)>2]
def atleast(ps,k):
    dist=[1.0]
    for p in ps:
        nd=[0]*(len(dist)+1)
        for i,v in enumerate(dist): nd[i]+=v*(1-p); nd[i+1]+=v*p
        dist=nd
    return sum(dist[max(k,0):])
def flex(legs,misses):
    ps=[l['p'] for l in legs]; n=len(legs); C=atleast(ps,n-misses)
    x=max(0.8,sum(l['odds']**2*l['p'] for l in legs)/sum(l['odds'] for l in legs))
    E=min(x,C**(1.0*(1-x))); return E/C,C
def book(sel):
    out=subprocess.run(['curl','-s','--compressed','-X','POST','https://www.sportybet.com/api/ng/orders/share',*PH,'--data',json.dumps({'selections':sel})],capture_output=True,text=True).stdout
    return json.loads(out)['data']['shareCode']
def load(code):
    d=json.loads(curl(f'https://www.sportybet.com/api/ng/orders/share/{code}'))['data']
    return [dict(eid=ev['eventId'],t=ev['estimateStartTime'],name=f"{ev['homeTeamName']} v {ev['awayTeamName']}",mk=m['desc'],spec=m.get('specifier',''),desc=o['desc'],odds=float(o['odds']),p=float(o.get('probability') or 0),active=o.get('isActive')!=0 and m.get('status')==0,win=o.get('isWinning'),refund=o.get('refundFactor'),status=ev.get('matchStatus'),score=ev.get('setScore','')) for ev in d['outcomes'] for m in ev['markets'] for o in m['outcomes']]
def parse_form(lst):
    r=[]
    for x in lst:
        try: hs,as_=[int(v) for v in x['score'].replace(' ','').split('-')]
        except: continue
        r.append((hs,as_) if x['home'].get('isOurTeam') else (as_,hs))
    return r
def scan(t0,t1,wd,only=None):
    os.makedirs(wd+'/ev',exist_ok=True); os.makedirs(wd+'/fm',exist_ok=True); os.chdir(wd)
    a=time.mktime(time.strptime(t0,'%Y-%m-%d %H:%M')); b=time.mktime(time.strptime(t1,'%Y-%m-%d %H:%M'))
    with cf.ThreadPoolExecutor(12) as ex:
        list(ex.map(lambda n: curl(f'https://www.sportybet.com/api/ng/factsCenter/pcUpcomingEvents?sportId=sr%3Asport%3A1&marketId=1&pageSize=100&pageNum={n}',f'p{n}.json'),range(1,int(os.environ.get('SBT_PAGES','14')))))
    days=sorted({time.strftime('%Y%m%d',time.gmtime(x)) for x in (a,b)})
    fmm=[]
    for dday in days:
        subprocess.run(['curl','-s','--compressed','-m','30',f'https://www.fotmob.com/api/data/matches?date={dday}','-H',UA,'-o',f'fm_{dday}.json'])
        try: fmm+=[(m['id'],m['home']['name'],m['away']['name']) for L in json.load(open(f'fm_{dday}.json'))['leagues'] for m in L['matches']]
        except: pass
    fx=[];seen=set()
    for f in glob.glob('p*.json'):
        try: d=json.load(open(f)).get('data') or {}
        except: continue
        for t in d.get('tournaments',[]):
            for e in t['events']:
                if e['eventId'] in seen: continue
                seen.add(e['eventId']); st=e['estimateStartTime']/1000
                if not (a<=st<=b) or 'SRL' in e['sport']['category']['tournament']['name'] or e['sport']['category']['name']=='Simulated Reality League': continue
                if only and e['sport']['category']['tournament']['name'] not in only: continue
                fx.append(dict(eid=e['eventId'],t=st,h=e['homeTeamName'],a=e['awayTeamName'],tour=e['sport']['category']['tournament']['name'],cat=e['sport']['category']['name']))
    P=[]
    for o in fx:
        hn,an=set(norm(o['h'])),set(norm(o['a'])); best=None
        for mid,fh,fa in fmm:
            x=len(hn&set(norm(fh))); y=len(an&set(norm(fa)))
            if x>=1 and y>=1 and (best is None or x+y>best[0]): best=(x+y,mid,fh+' v '+fa)
        if best: o['fm']=best[1]; o['fmname']=best[2]; P.append(o)
    def get(o):
        f1=f"fm/{o['fm']}.json"; f2="ev/"+o['eid'].replace(':','_')+".json"
        if not os.path.exists(f1): subprocess.run(['curl','-s','--compressed','-m','25',f"https://www.fotmob.com/api/data/matchDetails?matchId={o['fm']}",'-H',UA,'-o',f1])
        if not os.path.exists(f2): subprocess.run(['curl','-s','--compressed','-m','25','--get','https://www.sportybet.com/api/ng/factsCenter/event','--data-urlencode','eventId='+o['eid'],'--data-urlencode','productId=3',*SH,'-o',f2])
    with cf.ThreadPoolExecutor(6) as ex: list(ex.map(get,P))
    rows=[]
    for o in P:
        try: d=json.load(open(f"fm/{o['fm']}.json")); e=json.load(open("ev/"+o['eid'].replace(':','_')+".json"))['data']
        except: continue
        tf=d['content']['matchFacts'].get('teamForm') or []
        if len(tf)<2: continue
        H,A=parse_form(tf[0]),parse_form(tf[1])
        if len(H)<4 or len(A)<4: continue
        allg=H+A; n=len(allg)
        ins=[i['text'] for i in d['content']['matchFacts'].get('insights') or []]
        lu=d['content'].get('lineup') or {}
        out=[[u.get('name') for u in (lu.get(s) or {}).get('unavailable') or []] for s in ('homeTeam','awayTeam')]
        def S(s): return (H,A) if s=='h' else (A,H)
        def ratio(s,f):
            X,Y=S(s); return (sum(f(g,c) for g,c in X)+sum(f(c,g) for g,c in Y))/(len(X)+len(Y))
        hfav=None
        for m in e['markets']:
            if str(m['id'])=='1':
                od={x['desc']:float(x['odds']) for x in m['outcomes'] if x.get('odds')}
                if 'Home' in od and 'Away' in od: hfav=od['Home']<od['Away']
        for m in e['markets']:
            if m.get('status',0)!=0: continue
            mid=str(m['id']); sp=m.get('specifier','')
            line=float(sp.split('=')[1]) if sp.startswith('total=') else None
            for x in m['outcomes']:
                if not x.get('odds') or x.get('isActive',1)==0: continue
                dsc=x['desc']; p=float(x.get('probability') or 0); fr=None
                if not p or dsc.startswith('Under') or (mid=='29' and dsc=='No'): continue
                if line is not None and line==int(line): continue
                if mid=='18' and line: fr=sum(g+c>line for g,c in allg)/n
                elif mid=='29': fr=sum(g>0 and c>0 for g,c in allg)/n
                elif mid in('19','20') and line is not None:
                    s='h' if mid=='19' else 'a'
                    if line==0.5 and not ((s=='h')==hfav): continue
                    fr=ratio(s,lambda g,c,l=line: g>l)
                elif mid=='10': fr={'Home or Draw':ratio('h',lambda g,c:g>=c),'Draw or Away':ratio('a',lambda g,c:g>=c)}.get(dsc)
                elif mid=='1': fr={'Home':ratio('h',lambda g,c:g>c),'Away':ratio('a',lambda g,c:g>c)}.get(dsc)
                elif mid=='11':
                    s={'Home':'h','Away':'a'}.get(dsc)
                    if s:
                        X,Y=S(s); w=sum(g>c for g,c in X)+sum(c>g for g,c in Y); l=sum(g<c for g,c in X)+sum(c<g for g,c in Y); fr=w/(w+l) if w+l else None
                elif mid in('854','858') and sp=='total=2.5' and dsc=='Yes': fr=ratio('h' if mid=='854' else 'a',lambda g,c:g>c or g+c>2.5)
                elif mid in('860','862') and dsc=='Yes': fr=ratio('h' if mid=='860' else 'a',lambda g,c:g>c or (g>0 and c>0))
                if fr is None: continue
                rows.append(dict(eid=o['eid'],t=o['t'],h=o['h'],a=o['a'],tour=o['tour'],fmname=o['fmname'],mid=mid,spec=sp,oid=x['id'],desc=dsc,mdesc=m.get('desc',''),odds=float(x['odds']),p=p,form=fr,H=H,A=A,ins=ins,out=out))
    json.dump(rows,open('rows.json','w'))
    print(len(fx),'games in window;',len(P),'matched to FotMob;',len(rows),'options')
    return rows
if __name__=='__main__' and sys.argv[1]=='scan':
    scan(sys.argv[2],sys.argv[3],sys.argv[4] if len(sys.argv)>4 else '/tmp/claude-1000/sbt',sys.argv[5].split(',') if len(sys.argv)>5 else None)

# --- Multi-bet bonus (decoded from betslip-store.*.js, 19 Nov 2026) ---
def bonus_plan():
    d=json.loads(curl('https://www.sportybet.com/api/ng/promotion/v2/bonus/plans/valid'))['data']
    plan=d['entityList'][0]
    ratios={r['qualifyingSelections']:(r['min']/1e4,r['max']/1e4) for r in plan['bonusRatios']}
    factors={}
    for f in d.get('bonusFactorVOList',[]):
        if f.get('isEnabled'): factors[f.get('tournamentId') or f['sportId']]=f['bonusFactor']/1e4
    return dict(limit=plan['qualifyingOddsLimit']/1e4,factor=plan['factor']/1e4,ratios=ratios,factors=factors)
def payout(legs,stake,plan=None,sport='sr:sport:1',tournament=None):
    """legs: list of dict(odds,p). Returns (total_odds, bonus_ratio, bonus_amount, full_payout)."""
    plan=plan or bonus_plan()
    T=1.0
    for l in legs: T*=l['odds']
    Q=[l for l in legs if l['odds']>=plan['limit']]
    n=len(Q); ratio=0.0
    if n in plan['ratios']:
        mn,mx=plan['ratios'][n]
        bf=plan['factors'].get(tournament) or plan['factors'].get(sport,1.0)
        rtp=1.0
        for l in Q: rtp*=l['odds']*l['p']
        target=sum(l['odds']**2*l['p'] for l in Q)/sum(l['odds'] for l in Q)
        raw=math.floor(100*(round(target*1e4)/1e4*plan['factor']/rtp-1))/100
        cap=max(mn,mx*bf)
        ratio=min(max(raw,mn),cap)
    q=1.0
    for l in Q: q*=l['odds']
    b=round(stake*q*ratio,2)
    return T,ratio,b,round(stake*T+b,2)
