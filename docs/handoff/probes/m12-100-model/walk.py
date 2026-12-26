"""A model of docs/work/M12-100.md (and M10-17), no database: the tables of the plan as code, a source that
changes between any two calls, and a checker that knows whom the source gave which text."""
import random, sys, collections
PUB="public"; G=("g1","g2","g3"); USERS=G+("z",)
class Limit(Exception): pass
class Err(Exception): pass
class Gone(Exception): pass
class Denied(Exception): pass
class Large(Exception): pass
def sees(ev,u): return ev is not None and (PUB in ev or u in ev)
def names_new(cur,read,m): # does read name somebody whom cur lacks
    if cur is None: return True
    if "pubstr" not in m and PUB in cur: return False
    return bool(read-cur)
def meet(cur,read,m):
    if "pubstr" not in m:
        if PUB in read: return cur
        if PUB in cur: return read
    return cur&read
class Src:
    def __init__(s,r,kind,k=4):
        s.r=r; s.kind=kind; s.n=0; s.items={}; s.given=collections.defaultdict(set); s.log=[]; s.mirror={}; s.gpath=collections.defaultdict(set); s.hook=None; s.rev={}; s.reused=False; s.k=k
        for i in range(k): s.create(i)
        s.p=0
    def readers(s): return frozenset(s.r.choice([("g1",),("g2",),("g1","g2"),("g1","g2","g3"),(PUB,),(PUB,),()]))
    def create(s,i):
        s.n+=1; s.rev[s.n]=s.n; s.items[i]=dict(path=s.n*100,t=s.n,rd=s.readers(),den=False,big=False,hist={s.n}); s.log.append((i,"changed",s.n)); s.note(i)
    def note(s,i):
        it=s.items.get(i)
        if it and not it["den"]:
            for t in (it["hist"] if s.kind=="copy" else {it["t"]}):
                s.given[i,t]|={u for u in USERS if sees(it["rd"],u)}
            s.gpath[i,it["path"]]|={u for u in USERS if sees(it["rd"],u)}
    def step(s):
        r=s.r; i=r.randrange(s.k+(s.k>1)); it=s.items.get(i)
        if it is None:
            if r.random()<.6: s.create(i)
            return
        k=r.random()
        if r.random()<.2:   # closed, then written into; or cleaned, then opened
            s.n+=1; s.rev[s.n]=s.n; shut=r.random()<.5
            if shut: it["rd"]=frozenset(["g1"]); s.note(i)
            it["t"]=s.n; it["hist"]={s.n}; s.log.append((i,"changed",s.n)); s.note(i)
            if not shut: it["rd"]=r.choice([frozenset(G),frozenset([PUB])])
            return s.note(i)
        if k<.34:
            if r.random()<.12 and len(it["hist"])>1: it["t"]=r.choice(sorted(it["hist"]))
            else:
                s.n+=1; s.rev[s.n]=s.n
                if s.kind=="nocall" and s.reuse and r.random()<.3: s.rev[s.n]=s.rev[it["t"]]; s.reused=True
                it["t"]=s.n
            if s.kind=="copy" and r.random()<.35: it["hist"]=set()
            it["hist"].add(it["t"]); s.log.append((i,"changed",it["t"]))
        elif k<.42: s.n+=1; it["path"]=s.n*100; s.log.append((i,"changed",it["t"]))
        elif k<.80: it["rd"]=s.readers()
        elif k<.86: del s.items[i]; s.log.append((i,"deleted",None))
        elif k<.91: it["den"]=not it["den"]
        elif k<.95: it["big"]=not it["big"]; s.log.append((i,"changed",it["t"]))
        else: s.log.append((i,"changed",it["t"]))
        if k>=.34 and k<.8 and r.random()<.3: s.log.append((i,"changed",it["t"]))
        s.note(i)
    def tick(s,lim=True):
        while s.r.random()<s.p: s.step()
        if s.hook: s.hook()
        if s.p and lim:
            x=s.r.random()
            if x<s.pl: raise Limit
            if x<s.pl+s.pe: raise Err
    def fetch(s,i):
        s.tick(); src=s.mirror if s.kind=="copy" else s.items; it=src.get(i)
        if it is None: raise Gone
        if s.items.get(i,it)["den"]: raise Denied
        if it["big"]: raise Large
        return it["t"],(s.items.get(i,it) if s.kind!="copy" else it)["path"]
    def perms(s,i):
        try: s.tick()
        except Err: return None
        it=s.items.get(i)
        return None if it is None or it["den"] else it["rd"]
    def gives(s,refs):
        s.tick(); out=set()
        for i,c in refs:
            it=s.items.get(i)
            if it and not it["den"] and c[1]==it["path"] and c[0] in (it["hist"] if s.kind=="copy" else {it["t"]}): out.add((i,c))
        return out
    def sync_mirror(s): s.mirror={i:dict(v) for i,v in s.items.items()}
class Plat:
    def __init__(p,s,m,group=3): p.s=s; p.m=m; p.a={}; p.cp=0; p.group=group; p.bad=collections.Counter(); p.rows={}; p.call=s.kind!="nocall"; p.now=0; p.nested=False
    def get(p,i): return p.a.get(i)
    # writes -------------------------------------------------------------
    def ev(p,i,ev,at=None):
        a=p.a[i]; at=p.at.get(i,p.now) if at is None else at
        if at<a.get("at",0): return
        a["ev"]=ev; a["at"]=at; a["v"]=a.get("v",0)+1; p.mine.add(i)
        if ev is not None and a["live"] and a["t"]: p.rows[i,a["t"]]=ev
        p.check(i)
    def check(p,i):
        a=p.a[i]
        if not a["live"]: return
        for u in USERS:
            if not sees(a["ev"],u): continue
            if a["t"] and u not in p.s.gpath[i,a["path"]]: p.bad["path never given"]+=1
            if a["t"] and u not in p.s.given[i,a["t"]]: p.bad["text never given"]+=1
            for (j,t),e in p.rows.items():
                if j==i and t!=a["t"] and sees(e,u) and u not in p.s.given[i,t]: p.bad["older text never given"]+=1
    def moved(p,i):
        a=p.get(i)
        return p.snap is not None and (a or {}).get("v",0)!=p.snap.get(i,0) and i not in p.mine
    def withdraw(p,i,read):
        a=p.get(i)
        if not a or not a["live"] or a["ev"] is None: return
        if not a["t"]: return p.ev(i,read)
        cur=a["ev"]
        if read is None: return p.ev(i,None)
        if not names_new(cur,read,p.m): return p.ev(i,read)
        both=meet(cur,read,p.m)
        if both: p.ev(i,both)
        elif cur-read: p.ev(i,None)
    def write(p,i,c,read):  # content (or None) and its evidence in one transaction
        a=p.a.setdefault(i,{"path":None}); t=c and c[0]
        if p.moved(i) and "nomoved" not in p.m: return p.withdraw(i,read)
        if t and a.get("live") and a.get("t") and a["t"]!=t and p.s.rev[a["t"]]==p.s.rev[t]:
            if "nohash" in p.m: a["path"]=c[1]; return p.ev(i,read)
            return p.withdraw(i,read)
        a.update(live=True,t=t,stale=False,ev=None,path=c[1] if c else a["path"]); a["at"]=0; p.ev(i,read)
    def delete(p,i):
        if p.get(i) and not p.moved(i): p.a[i].update(live=False,v=p.a[i].get("v",0)+1,at=0)
    def deny(p,i):
        a=p.get(i)
        if a and a["live"] and not p.moved(i): a.update(ev=None,stale=True,at=p.now,v=a.get("v",0)+1)
    def unconfirmed(p,i,read):
        a=p.get(i)
        if a and a["live"]: p.withdraw(i,read); a["stale"]=True
    # one item -----------------------------------------------------------
    def read(p,i):
        r=p.s.perms(i); p.now+=1; p.at[i]=p.now
        if p.seen.get(i,"off")=="off": p.seen[i]=[]
        p.seen[i].append(r)
        return r
    def fetch(p,i):
        try: return p.s.fetch(i)
        except (Gone,Denied): p.seen[i]="off"; p.off.add(i); raise
    def same(p,got,c):
        if "nopath" not in p.m and got[1]!=c[1]: return False
        return got[0]==c[0] or ("nohash" in p.m and p.s.rev[got[0]]==p.s.rev[c[0]])
    def ask(p,refs):
        """{ref: yes|no|err|gone|denied}"""
        if p.call:
            try: y=p.s.gives(refs)
            except Err: return {x:"err" for x in refs}
            return {x:"yes" if x in y else "no" for x in refs}
        (x,)=refs
        try: return {x:"yes" if p.same(p.fetch(x[0]),x[1]) else "no"}
        except Gone: return {x:"gone"}
        except Denied: return {x:"denied"}
        except (Err,Large): return {x:"err"}
    def take(p,i,kind,ref,read):
        p.wait.append([i,kind,ref,read])
        if not p.call or len(p.wait)>=p.group: p.flush()
    def flush(p):
        if not p.wait: return
        w=p.wait
        if "noask" in p.m: ans={(x[0],x[2]):"yes" for x in w}
        else: ans=p.ask([(x[0],x[2]) for x in w])
        again=[]
        for x in list(w):
            i,kind,ref,read=x; k=ans[i,ref]
            if k in("gone","denied") and "ignoreoff" in p.m: k="err"; 
            if k=="gone": p.delete(i)
            elif k=="denied": p.deny(i)
            elif kind=="rest":
                a=p.get(i)
                p.ev(i,read) if k=="yes" and a["live"] and ("nomoved" in p.m or ((a["t"],a["path"])==ref and not p.moved(i))) else p.withdraw(i,read)
            elif k=="yes": p.write(i,ref,read)
            elif k=="err": p.unconfirmed(i,read)
            else: again.append(x); continue
            w.remove(x)
        got=[]
        for x in again:
            i=x[0]
            try: x[2]=p.fetch(i); got.append(x); continue
            except Gone: 
                if "ignoreoff" in p.m: p.unconfirmed(i,x[3])
                else: p.delete(i)
            except Denied:
                if "ignoreoff" in p.m: p.unconfirmed(i,x[3])
                else: p.deny(i)
            except (Err,Large): p.unconfirmed(i,x[3])
            w.remove(x)
        for x in got: 
            r2=p.read(x[0]); x.append(x[3]); 
            if "firstread" not in p.m or r2 is None: x[3]=r2
            else: x[4]=r2
            if x[3] is None: 
                p.unconfirmed(x[0],None); w.remove(x)
        got=[x for x in got if x in w]
        def second(xs):
            if "bothreads" in p.m and not p.call:
                for x in xs:
                    b=meet(x[4],x[3],p.m) if x[4] is not None else frozenset()
                    p.write(x[0],x[2],b) if b else p.unconfirmed(x[0],x[3]); w.remove(x)
                return
            ans=p.ask([(x[0],x[2]) for x in xs])
            for x in xs:
                k=ans[x[0],x[2]]
                if k in("gone","denied") and "ignoreoff" in p.m: k="err"
                if k=="gone": p.delete(x[0])
                elif k=="denied": p.deny(x[0])
                elif k=="yes": p.write(x[0],x[2],x[4] if "firstread" in p.m else x[3])
                else: p.unconfirmed(x[0],x[3])
                w.remove(x)
        if got: second(got)
    def changed(p,i,rev):
        a=p.get(i)
        try: t=p.fetch(i)
        except Gone: return p.delete(i)
        except Denied: return p.deny(i)
        except (Err,Large) as e:
            held=a and a["live"] and a["t"] and p.s.rev[a["t"]]==p.s.rev[rev]
            r=p.read(i)
            if held and r is None: return p.ev(i,None)
            if held:
                if not names_new(a["ev"],r,p.m): return p.ev(i,r)
                if "noask" in p.m: return p.ev(i,r)
                return p.take(i,"rest",(a["t"],a["path"]),r) if p.call else p.withdraw(i,r)
            return p.write(i,None,r)
        r=p.read(i)
        if r is None: return p.write(i,t,None)
        p.take(i,"new",t,r)
    def run(p,what):
        keep={k:getattr(p,k,None) for k in("seen","off","wait","snap","mine","at")}
        p.at={}; p.mine=set(); p.snap={i:a.get("v",0) for i,a in p.a.items()} if what=="reconcile" else None
        p.conced=False
        if what=="reconcile" and p.conc:
            def hook():
                if p.nested or p.s.r.random()>.08: return
                p.nested=True; h=(p.s.mirror,p.s.p); p.s.p=0 if p.s.r.random()<.5 else h[1]
                try: p.run("sync")
                finally: p.s.mirror,p.s.p=h; p.nested=False; p.conced=True
            p.s.hook=hook
        try: return p.run1(what)
        finally:
            if p.nested:
                for k,v in keep.items(): setattr(p,k,v)
            else: p.s.hook=None
    def run1(p,what):
        before={(i,u) for i,a in p.a.items() for u in USERS if a["live"] and a["t"] and sees(a["ev"],u)}
        p.seen={}; p.off=set(); p.wait=[]; p.s.sync_mirror(); ok=True
        try:
            if what=="sync":
                evs=p.s.log[p.cp:]; end=len(p.s.log)
                for i,k,rev in evs:
                    if any(x[0]==i for x in p.wait): p.flush()
                    if k=="deleted": p.seen[i]="off"; p.off.add(i); p.delete(i)
                    else: p.changed(i,rev)
                p.flush(); p.cp=end
            else:
                src=p.s.mirror; lst=[(i,(v["t"],v["path"])) for i,v in sorted(src.items()) if not v["den"]]; p.s.tick(False); full={i for i in src}
                for i,rev in lst:
                    a=p.get(i)
                    if not a or not a["live"] or not a["t"] or p.s.rev[a["t"]]!=p.s.rev[rev[0]] or a["path"]!=rev[1] or a["stale"]: p.changed(i,rev[0]); continue
                    r=p.read(i)
                    if p.moved(i) and "nomoved" not in p.m: p.withdraw(i,r)
                    elif r is None or not names_new(a["ev"],r,p.m): p.ev(i,r)
                    else: p.take(i,"rest",(a["t"],a["path"]),r)
                p.flush()
                for i in list(p.a):
                    if i not in dict(lst) and p.a[i]["live"] and not p.moved(i):
                        p.delete(i) if i not in full else p.deny(i)
        except Limit:
            ok=False
            if "limitnothing" not in p.m:
                for x in p.wait: p.withdraw(x[0],x[3])
            p.wait=[]
        for i,sn in p.seen.items():
            a=p.get(i)
            if not a or not a["live"] or not a["t"]: continue
            for u in USERS:
                v=sees(a["ev"],u)
                if p.conced or p.nested: continue
                if v and (sn=="off" or (sn and not sees(sn[-1],u))): p.bad["withdrawal or deletion seen and lost"]+=1
        for i,u in before:
            if p.conced or p.nested: break
            sn=p.seen.get(i); a=p.a[i]
            if sn and i not in p.off and all(sees(x,u) for x in sn) and not(a["live"] and sees(a["ev"],u)): p.bad["reader hidden"]+=1
        return ok
    def equal(p):
        for i in set(p.a)|set(p.s.items):
            it=p.s.items.get(i); a=p.get(i)
            for u in USERS:
                want=it["t"] if it and not it["den"] and not it["big"] and sees(it["rd"],u) else None
                have=a["t"] if a and a["live"] and sees(a["ev"],u) else None
                if it and it["big"] and have==it["t"] and sees(it["rd"],u): continue
                if want!=have: p.bad["not equal at the end"]+=1
def walk(seed,kind,m,group,pl,pe,conc=False,reuse=False):
    r=random.Random(seed); s=Src(r,kind,[1,4][seed%2]); s.reuse=reuse; p=Plat(s,m,group); s.pl=pl; s.pe=pe; p.conc=conc
    for _ in range(r.randrange(4,12)):
        s.p=r.choice([.0,.2,.5,.65]); p.run(r.choice(["sync","reconcile"])); s.p=0
        for _ in range(r.randrange(0,3)): s.step()
    s.p=0; p.run("sync"); p.run("reconcile"); p.run("reconcile"); s.reused or p.equal()
    return p.bad
if __name__=="__main__":
    n=int(sys.argv[1])
    for m in ("","noask","bothreads","limitnothing","firstread","ignoreoff","pubstr","nopath","nohash","nomoved"):
        for kind in ("nocall","live","copy"):
            tot=collections.Counter(); w=0
            for seed in range(n):
                b=walk(seed,kind,{m},[1,3,50][seed%3],*[(0,0),(.05,0),(0,.05),(.04,.04)][seed%4],seed%5==1,seed%5==2); w+=bool(b); tot.update(b.keys())
            print(f"{m or 'THE PLAN':13} {kind:7} walks red {w}/{n} {dict(tot)}",flush=True)
