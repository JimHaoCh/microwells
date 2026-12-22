"""Independent P1 qualification and guard tests. Offline. Requires matrix714.py.
From a directory containing v0713/tests and v0714/tests:
    python -B v0714/audit/delivery714.py v0713 delivery-baseline.json
    python -B v0714/audit/delivery714.py v0714 delivery-baseline.json
Also accepts an extracted v0714 payload in place of the last argument.
"""
import itertools, json, sys
import matrix714 as q
REPORT = sys.argv.pop() if len(sys.argv)>2 and sys.argv[-1].endswith('.json') else None
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import subprocess
assert __debug__
P,V=q.P,q.V
BAD=26844
PATTERNS=('clear','late','relapse','burst','stuck','flap')
PREFIXES={'none':[],'one':[1],'two':[1,1],'five':[1]*5,'inactive':[1,1,1,0],'broken':[1,1,0,1]}
RETRY=('two','five')
FAULTS=('valve-port','valve-target','valve-alarm','pump-alarm','wrong-speed',
        'motion','nonzero-goal','wrong-code','nonzero','drop','crc','stale','cancel')


def case(speed,consent,rinsing,prefix,pattern,at=0,fault=None,hit_motion=1,clear_l1=0):
    zeros=PREFIXES[prefix]
    eligible=prefix in RETRY
    success=(not fault and ((pattern=='clear' and hit_motion==1) or (eligible and pattern not in ('stuck','flap'))))
    index=post=n=0
    stopped=active=fired=False
    wire=[]; probes=[]; ticks=[]
    with q.rig(1,speed,consent) as t:
        wash,delivery,rinse=t.project['steps']
        if rinsing:
            rinse['flowUlMin']=60*speed
            delivery['flowUlMin']=120
            t.project['steps']=[wash,rinse,delivery]
        prior=[(2,1),(1,1)]+[(0,m) for m in zeros]
        origin=t.rig.reply
        milestones=q.capture_review(t.runner,wire)
        def setpump(v,m):
            t.pump.update({3:v,4:0,7:speed,8:m})
        def read(p,r,count):
            nonlocal index,post
            if not active or p!=P or r!=3: return
            assert count==2
            if not stopped:
                if index<len(prior):
                    setpump(*prior[index])
                elif len(prior)<index<=len(prior)+clear_l1:
                    setpump(0,0)
                else:
                    setpump(BAD,hit_motion)
                index+=1
            elif not fired:
                post+=1
                probes.append(t.t)
                if pattern=='clear':          z=True
                elif pattern=='late':         z=post>=2
                elif pattern=='relapse':      z=post!=6
                elif pattern=='burst':        z=post not in (1,2,3,5,8,10)
                elif pattern=='flap':         z=(post%2==0)
                elif pattern=='stuck':        z=False
                else: raise AssertionError(pattern)
                setpump(0 if z else BAD,0)

        def inject():
            nonlocal fired
            fired=True
            setpump(0,0)
            if fault=='valve-port': t.valve[1]=8
            elif fault=='valve-target': t.valve[2]=8
            elif fault=='valve-alarm': t.valve[31]=1
            elif fault=='pump-alarm': t.pump[31]=1
            elif fault=='wrong-speed': t.pump[7]=3-speed
            elif fault=='motion': t.pump[8]=1
            elif fault=='nonzero-goal': t.pump[4]=1
            elif fault=='wrong-code': t.pump[3]=26843
            elif fault=='nonzero': t.pump[3]=1
            elif fault=='cancel': t.runner.stop()
            elif fault in ('crc','drop','stale'): pass
            else: raise AssertionError(fault)

        def reply(p,tx):
            nonlocal n,active,stopped,fired
            assert tx!=q.TX_HOME
            rx=origin(p,tx)
            if tx[1]==6:
                if p==P and tx==q.modbus.write_request(128,4,0):
                    n+=1
                    active=n==2
                elif p==P and tx==q.TX_STOP:
                    assert active and not stopped
                    stopped=True
                    setpump(BAD,0)
                else:
                    active=False
            if active:
                t.t+=.024
            if active and stopped and at and post==at and p==P and tx==q.modbus.read_request(128,7,2):
                if not fired:
                    inject()
                else:
                    if fault=='drop':rx=b''
                    elif fault=='crc':rx=rx[:-1]+bytes([rx[-1]^1])
                    elif fault=='stale':t.t+=.901
            ticks.append(t.t)
            wire.append((p,tx,rx))
            return rx
        t.rig.on_read=read
        t.rig.reply=reply
        s=t.execute(state='completed' if success else 'stopped' if fault=='cancel' else 'fault')
        assert fired==bool(fault) and stopped and index>=len(prior)+1
        assert [(p,tx) for p,tx,rx in wire]==t.rig.frames
        assert not q.service_guard.pending(t.root)
        assert t.runner.record.marker.exists()==s['recoveryRequired']==(not success)
        assert not s['physicalStopConfirmed'] and not s.get('autoP8HomeCount')
        writes=[(V,2,7),(P,7,2),(P,4,100),(V,2,8),(P,7,speed),(P,4,0),
                (V,2,7 if rinsing else 2),(P,7,2),(P,4,100),(V,2,1),(P,7,speed),(P,4,0),q.STOP]
        if success:
            writes.extend([(V,2,2 if rinsing else 7),(P,7,2),(P,4,100),(V,2,1),(P,7,2),(P,4,0)])
        assert t.commands==writes,(t.commands,writes)
        log=t.runner.record.read(s['runId'])
        assert not any(e.get('kind','').startswith('automatic_p8_') for e in log['events'])
        reviews=[e for e in log['events'] if e.get('kind')=='automatic_zero_review']
        assert len(reviews)==int(success)
        if success:
            assert log['archiveState']=='complete'
            pairs=q.check_six(wire,milestones,1,speed,False)
            assert n==3 and len(milestones)==1
            if pattern!='clear':
                assert pairs[-6:]==[[0,0]]*6 and [BAD,0] in pairs[:-6]
                assert reviews[0]['evidence']['anomaly']['movingAtTargetSamples']==len(zeros)
            assert reviews[0]['volumeConfirmed'] is False and reviews[0]['portId']==1
            assert reviews[0]['strokeIndex']==4 and reviews[0]['level']==2
        else:
            assert not milestones and n==2
            assert log['archiveState']=='incomplete'
            if not eligible:
                assert post<=6
            elif not fault:
                assert len(probes)>6 and probes[-1]-probes[0]<=5.2
            t.runner.shutdown()
            restarted=q.executor.Runner(storage=t.root, clock=lambda:t.t, app_version=q.VERSION)
            try:
                state=restarted.snapshot()
                assert state['recoveryRequired'] and not state.get('autoP8HomeUnconfirmed')
                assert t.commands==writes
            finally:
                restarted.shutdown()
        prefix_hash=q.alternating_tail(wire,ticks,1,speed) if eligible and pattern=='flap' else None
        return [s['state'],len(wire),q.sha([(p,tx.hex(),rx.hex()) for p,tx,rx in wire]),prefix_hash]


def cases():
    for row in itertools.product((1,2),(False,True),(False,True),PREFIXES,PATTERNS):
        yield 'routes',row
    for speed,consent,prefix,l1 in itertools.product((1,2),(False,True),('two','five'),(0,1,2)):
        yield 'stationary',(speed,consent,False,prefix,'late',0,None,0,l1)
    for speed,consent,at,fault in itertools.product((1,2),(False,True),(1,2,7),FAULTS):
        yield 'negative',(speed,consent,False,'five','late',at,fault)


def shard(i):
    results=[]
    for name,row in list(cases())[i::4]:
        try:
            results.append((name,case(*row)))
        except Exception:
            print('P1 guard case',name,row,file=sys.stderr)
            raise
    print(json.dumps(results))


def main():
    if len(sys.argv)>2:
        shard(int(sys.argv[2]))
        return
    def task(i):
        return json.loads(subprocess.check_output(
            [sys.executable,'-B',str(Path(__file__).resolve()),str(q.base),str(i)]))
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows=[row for piece in pool.map(task,range(4)) for row in piece]
    print(q.VERSION,'virtual RTU, no external I/O. P1 chip delivery and P1 chip rinse after a completed P8 wash.')
    print('Original zero prefix with motion 1: none, one, two, five; controls ending in 0 or 0,1.')
    print('Both speeds, P8 opt-in and opt-out, post-STOP cases:',', '.join(PATTERNS))
    print('Stationary tests force a second paired 26844 during Level 1 after zero, one or two clean pairs.')
    total=0
    for name in ('routes','stationary','negative'):
        data=[s for key,s in rows if key==name]
        if not data:continue
        total+=len(data)
        print('PASS',name,len(data),'completed',sum(s[0]=='completed' for s in data),
              'held',sum(s[0]=='fault' for s in data),'stopped',sum(s[0]=='stopped' for s in data))
    print('Guard faults:',', '.join(FAULTS))
    assert total==len(list(cases()))
    print('PASS',total,'verified exact writes and expected lock status. No HOME or automatic diversion from P1.')
    print('Result digest',q.sha(rows))
    if REPORT:
        file=Path(REPORT)
        assert file.suffix=='.json'
        if q.old:
            file.write_text(json.dumps(dict(version=q.VERSION,digest=q.sha(rows),cases=rows)),encoding='utf-8')
        else:
            old=json.loads(file.read_text(encoding='utf-8'))
            assert old['version']=='0.7.13' and len(old['cases'])==len(rows) and old['digest']==q.sha(old['cases'])
            pairs=list(zip(old['cases'],rows,strict=True))
            same=sum(a==b for a,b in pairs)
            print('Ordered wire replies/requests and outcomes identical to 0.7.13:',same,'of',len(rows))
            ordered=[row for i in range(4) for row in list(cases())[i::4]]
            assert all(a[0]==b[0]==meta[0] for (a,b),meta in zip(pairs,ordered,strict=True))
            assert same==452 and len(rows)==468
            for ((_,a),(_,b)),(name,arg) in zip(pairs,ordered,strict=True):
                if name=='routes' and arg[3] in RETRY and arg[4]=='flap':
                    assert a[0]==b[0]=='fault' and a[1]==b[1]+9 and a[3] and a[3]==b[3]
                else:
                    assert a==b
            print('PASS 16 eligible constant alternations. Same frames through 4480 ms; final 17 FC03 became 8. Both locked.')
            print('P1 rinse, delivery, and guard responses unchanged.')


if __name__=='__main__':
    main()
