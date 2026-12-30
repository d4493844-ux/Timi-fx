import csv,re,collections,datetime as dt,random,statistics as st,sys
# usage: python3 entry_slip_line.py timi_trades.csv TIMI_ExitManager_log.csv [halfway_R]
# Boom 500 sells: what separates the trades that went from halfway to TP from the ones that turned.
T=sys.argv[1]; X=sys.argv[2]
P=lambda s:dt.datetime.strptime(s,'%Y.%m.%d %H:%M:%S')
opn={}; lastsz=None; exe={}
for r in csv.reader(open(T)):
    if len(r)<10 or r[2]!='Boom 500 Index': continue
    if r[1]=='sizing': lastsz=r[8]
    elif r[1]=='exec':
        m=re.search(r'id=(\d+).*slip_u=([\d.-]+) to_fill_s=([\d.]+) size_by=(\w+)',r[8])
        if m: exe[m.group(1)]=(float(m.group(2)),float(m.group(3)),m.group(4))
    elif r[1]=='open':
        m=re.search(r'ticket=(\d+)',r[9]); eq=float(r[10].split('=')[1]) if r[10].startswith('eq') else None
        if not m: continue
        sp=re.search(r'spike_pts=([\d.]+)',lastsz or ''); 
        opn[m.group(1)]=dict(t=P(r[0]),side=r[3],lots=float(r[4]),price=float(r[5]),sl=float(r[6]),tp=float(r[7]),spread=float(r[8]),spike=float(sp.group(1))/1000 if sp else None,eq=eq)
rows=[]
for r in csv.DictReader(open(X)):
    if r['symbol']!='Boom 500 Index' or r['side']!='SELL': continue
    o=opn.get(r['position']); 
    if not o: continue
    R=float(r['R']); d=dict(pid=r['position'],t=o['t'],close=P(r['time']),reason=r['reason'],R=R,best=float(r['best_R']),res=float(r['result_R']),usd=float(r['profit']),mins=float(r['minutes_open']))
    d['tpR']=abs(o['price']-o['tp'])/R if o['tp'] else None
    d.update(spread=o['spread'],stopR=R,spike=o['spike'],spike_over_R=(o['spike']/R if o['spike'] else None),lots=o['lots'],hour=o['t'].hour,wday=o['t'].weekday())
    e=exe.get(r['position']); 
    if e: d.update(slip=e[0],fill=e[1],floor=1 if e[2]=='floor' else 0)
    rows.append(d)
rows.sort(key=lambda d:d['t'])
# context: previous trade
for i,d in enumerate(rows):
    p=rows[i-1] if i else None
    d['gap_min']=(d['t']-p['close']).total_seconds()/60 if p else None
    d['prev_win']=(1 if p['usd']>0 else 0) if p else None
    d['prev_res']=p['res'] if p else None
    last3=rows[max(0,i-3):i]; d['loss3']=sum(1 for q in last3 if q['usd']<=0) if last3 else None
    d['prev_spikehit']=(1 if p['res']<-1.05 else 0) if p else None
    d['dayn']=sum(1 for q in rows[:i] if q['t'].date()==d['t'].date())
print('Boom sells Dec 15-29 joined:',len(rows), 'first',rows[0]['t'],'last',rows[-1]['t'])
print('tpR spread', [round(x,2) for x in st.quantiles([d['tpR'] for d in rows if d['tpR']],n=10)])
H=float(sys.argv[3]) if len(sys.argv)>3 else 0.375
START=dt.datetime(2026,12,18)
hw=[d for d in rows if d["best"]>=H and d["t"]>=START]
for d in hw: d['lab']='TP' if d['reason']=='take profit' else ('turned' if d['usd']<=0 else 'other')
c=collections.Counter(d['lab'] for d in hw); print('reached',H,'R:',len(hw),dict(c),'turned $',round(sum(d['usd'] for d in hw if d['lab']=='turned'),1),'TP $',round(sum(d['usd'] for d in hw if d['lab']=='TP'),1))
keys=['spread','stopR','spike','spike_over_R','lots','hour','wday','slip','fill','floor','gap_min','prev_win','prev_res','loss3','prev_spikehit','dayn','tpR']
A=[d for d in hw if d['lab']=='TP']; B=[d for d in hw if d['lab']=='turned']
random.seed(1)
for k in keys:
    a=[d[k] for d in A if d.get(k) is not None]; b=[d[k] for d in B if d.get(k) is not None]
    if len(a)<5 or len(b)<5: continue
    obs=st.mean(a)-st.mean(b); pool=a+b; n=len(a); cnt=0
    for _ in range(3000):
        random.shuffle(pool)
        if abs(st.mean(pool[:n])-st.mean(pool[n:]))>=abs(obs): cnt+=1
    print(f'{k:13s} TP {st.mean(a):9.3f}  turned {st.mean(b):9.3f}  p={(cnt+1)/3001:.3f}')
# out of sample line search
hw2=[d for d in hw if d['lab'] in('TP','turned')]
cut=int(len(hw2)*0.6); tr,te=hw2[:cut],hw2[cut:]
print('train',len(tr),tr[0]['t'].date(),'-',tr[-1]['t'].date(),' test',len(te),te[0]['t'].date(),'-',te[-1]['t'].date())
def score(ds,k,th,dirn):
    f=[d for d in ds if d.get(k) is not None and ((d[k]<th) if dirn<0 else (d[k]>th))]
    tc=sum(1 for d in f if d['lab']=='turned'); tpc=sum(1 for d in f if d['lab']=='TP')
    return tc,tpc
def gain(ds,k,th,dirn):
    g=0
    for d in ds:
        if d.get(k) is None: continue
        if (d[k]<th) if dirn<0 else (d[k]>th):
            perR=abs(d['usd']/d['res']) if abs(d['res'])>0.02 else None
            if perR: g+= H*perR - d['usd']
    return g
best=[]
for k in keys:
    vals=sorted(set(d[k] for d in tr if d.get(k) is not None))
    if len(vals)<2: continue
    nT=sum(1 for d in tr if d['lab']=='turned'); nP=len(tr)-nT
    for th in vals:
        for dirn in(-1,1):
            tc,tpc=score(tr,k,th,dirn)
            if tc<3: continue
            j=tc/nT - tpc/nP
            best.append((j,k,th,dirn,tc,tpc))
best.sort(reverse=True)
nTe=sum(1 for d in te if d['lab']=='turned'); nPe=len(te)-nTe
nTr=sum(1 for d in tr if d['lab']=='turned'); nPr=len(tr)-nTr
seen=set()
for j,k,th,dirn,tc,tpc in best:
    if k in seen: continue
    seen.add(k)
    tc2,tpc2=score(te,k,th,dirn)
    print(f'{k:13s} {"<" if dirn<0 else ">"}{th:9.3f} train: turners {tc}/{nTr} TP cut {tpc}/{nPr} gain ${gain(tr,k,th,dirn):7.1f} | test: turners {tc2}/{nTe} TP cut {tpc2}/{nPe} gain ${gain(te,k,th,dirn):7.1f}')
    if len(seen)>=8: break
def bankgain(ds,hair=0.06):
    g=0;n=0
    for d in ds:
        perR=abs(d['usd']/d['res']) if abs(d['res'])>0.02 else d['lots']*1.0
        g+=(H-hair)*perR-d['usd']; n+=1
    return g
allhw=hw  # include 'other'
print('bank ALL at halfway: train $%.1f  test $%.1f  whole $%.1f (n=%d)'%(bankgain([d for d in allhw if d['t']<=tr[-1]['t']]),bankgain([d for d in allhw if d['t']>tr[-1]['t']]),bankgain(allhw),len(allhw)))
by=collections.defaultdict(list)
for d in allhw: by[d['t'].date()].append(d)
for k,v in sorted(by.items()): print(k,len(v),'TP',sum(d['lab']=='TP' for d in v),'turned',sum(d['lab']=='turned' for d in v),'bank-all $%.1f'%bankgain(v))
random.seed(5); gs=[]
for _ in range(2000):
    f=random.sample(te,26); gs.append((sum(d['lab']=='turned' for d in f),sum(d['lab']=='TP' for d in f)))
print('random 26 of test: turners mean %.1f (95%% %d), TP cut mean %.1f'%(st.mean(g[0] for g in gs),sorted(g[0] for g in gs)[1900],st.mean(g[1] for g in gs)))
print('--- check')
sl=[d for d in hw2 if d.get('slip') is not None]; print('with exec line',len(sl),'of',len(hw2),'first',sl[0]['t'] if sl else None)
print('slip values',collections.Counter(round(d['slip'],3) for d in sl).most_common(8))
for lab in('TP','turned'): print(lab,'slip<0.011',sum(1 for d in sl if d['lab']==lab and d['slip']<0.011),'of',sum(1 for d in sl if d['lab']==lab))
bd=collections.defaultdict(list)
for d in hw2: bd[d['t'].date()].append(d['tpR'])
print('tpR by day',[(str(k)[5:],round(st.median(v),3)) for k,v in sorted(bd.items())])
def permtest(k,th,dirn):
    f=[d for d in te if d.get(k) is not None and ((d[k]<th) if dirn<0 else (d[k]>th))]
    obs=gain(te,k,th,dirn); n=len(f); pool=[d for d in te if d.get(k) is not None]
    random.seed(2); c=0
    for _ in range(3000):
        s=random.sample(pool,n); g=0
        for d in s:
            perR=abs(d['usd']/d['res']) if abs(d['res'])>0.02 else None
            if perR: g+=H*perR-d['usd']
        if g>=obs: c+=1
    print(k,th,'flagged',n,'test gain',round(obs,1),'random same-size beats it',round(c/3000,3))
permtest('tpR',1.666,1); permtest('slip',0.011,-1)
print('--- slip by day (turned/TP)')
for k in sorted(set(d['t'].date() for d in sl)):
    v=[d for d in sl if d['t'].date()==k]
    lo=[d for d in v if d['slip']<0.011]; hi=[d for d in v if d['slip']>=0.011]
    f=lambda s:'%d/%d'%(sum(d['lab']=='turned' for d in s),sum(d['lab']=='TP' for d in s))
    print(k,'low slip',f(lo),' high slip',f(hi))
def g2(ds,hair):
    g=0
    for d in ds:
        if d.get('slip') is not None and d['slip']<0.011:
            perR=abs(d['usd']/d['res']) if abs(d['res'])>0.02 else None
            if perR: g+=(H-hair)*perR-d['usd']
    return g
print('slip line gain with 0.06R close cost: all',round(g2(sl,0.06),1),' test',round(g2(te,0.06),1))
