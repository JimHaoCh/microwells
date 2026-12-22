"""P8 sustained oscillation tests with instrumented in-memory RTU only.
Run python -B v0714/audit/alternation714.py v0714 with matrix714.py
in the same folder as this file. Supply v0713 to check historical behavior.
Pass an extra .json filename when running v0713 and again on v0714 for wire comparisons.
No physical exposure, native GUI, actual volume, or temperature is tested.
"""
import itertools, json, sys
import matrix714 as q
REPORT = sys.argv.pop() if len(sys.argv)>2 and sys.argv[-1].endswith('.json') else None
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import subprocess
from collections import Counter
assert __debug__
P,V=q.P,q.V
BAD=26844
FAULTS=('valve-port','valve-target','valve-alarm','pump-alarm','wrong-speed',
        'motion','nonzero-goal','wrong-code','nonzero','drop','crc','stale',
        'cancel','moving-bad')
read=lambda reg:q.modbus.read_request(128,reg,2)
PROBE=((V,27,[128,4,1,256,0]),(V,29,[1]),(V,1,[8,8]),
       (P,27,[128,4,512,256,0]),(P,29,[512]),(P,3,None),(P,7,None))


def latest_four(wire,speed):
    last=wire[-28:]
    raws=[]
    for i,(p,tx,rx) in enumerate(last):
        device,reg,wanted=PROBE[i%7]
        assert p==device and tx==q.modbus.read_request(128,reg,5 if reg==27 else 1 if reg==29 else 2)
        actual=q.modbus.decode_response(tx,rx)
        if reg==3:
            assert actual[0] in (0,BAD) and actual[1]==0
            raws.append(actual[0])
        elif reg==7:
            assert actual==[speed,0]
        else:
            assert actual==wanted
    assert len(raws)==4 and raws[-1]==BAD and raws.count(BAD)>=2,raws
    return raws


def run(speed,prior,lag,first,scenario,inject_at=0,fault=None):
    index=after=n=post=final=0
    active=stopped=homed=fired=False
    began=home_time=None
    wire=[]; seq=[]; stamped=[]; four=[]
    final_clock=[]
    ticks=[]
    crossing=[]
    with q.rig(8,speed,True) as t:
        t.project['steps']=[q.recipes.wash(100,2)]
        t.project['steps'][0]['flowUlMin']=60*speed
        origin=t.rig.reply
        milestones=q.capture_review(t.runner,wire)
        emit=t.runner.event
        def event(*args,**kwargs):
            if kwargs.get('kind')=='automatic_p8_assessment':
                stamped.append((t.t-began,len(wire)))
                assert 5<=t.t-began<5.5 and not homed and stopped and len(stamped)==1
            return emit(*args,**kwargs)
        t.runner.event=event
        def setpump(v,m=0):
            t.pump.update({3:v,4:0,7:speed,8:m})

        def disturb():
            nonlocal fired
            fired=True
            if fault=='valve-port': t.valve[1]=1
            elif fault=='valve-target': t.valve[2]=1
            elif fault=='valve-alarm': t.valve[31]=1
            elif fault=='pump-alarm': t.pump[31]=1
            elif fault=='wrong-speed': t.pump[7]=3-speed
            elif fault=='motion': setpump(0,1)
            elif fault=='moving-bad':setpump(BAD,1)
            elif fault=='nonzero-goal': t.pump[4]=1
            elif fault=='wrong-code': t.pump[3]=26843
            elif fault=='nonzero': t.pump[3]=1
            elif fault=='cancel': t.runner.stop()
            elif fault in ('crc','drop','stale'): pass
            else: raise AssertionError(fault)

        def readback(p,r,count):
            nonlocal post,index,after
            if not active or p!=P or r!=3: return
            assert count==2
            if not stopped:
                index+=1
                setpump(prior if index==1 else BAD,1)
            elif homed:
                post+=1
                if scenario=='still-bad': setpump(BAD)
                elif scenario=='post-alternate':setpump(0 if post%2 else BAD)
                elif scenario=='last-relapse':setpump(BAD if post==7 else 0)
                else:setpump(0)
            else:
                after+=1
                if fired:return
                if scenario.startswith('intent-') and after<=6:
                    setpump(0 if after==5 else BAD)
                elif final and scenario in ('final-clear','intent-clear'):
                    setpump(0)
                elif final and scenario=='rapid-clear':
                    setpump(BAD if final==1 else 0)
                elif final and scenario=='fourth-clear':
                    setpump(BAD if final in (1,3) else 0)
                elif final and scenario=='cold':
                    setpump(0 if final%2 else BAD)
                else:
                    setpump(BAD if (after%2==1)==first else 0)
                seq.append(t.pump[3])

        def reply(p,tx):
            nonlocal n,active,stopped,homed,began,home_time,final,four
            at_final=(stopped and not homed and bool(stamped))
            if at_final and p==V and tx==q.modbus.read_request(128,27,5):
                final+=1
                final_clock.append(t.t-began)
                if fault and final==inject_at:
                    disturb()
            if p==P and tx==q.TX_HOME:
                assert active and stopped and not homed
                assert not fault and q.service_guard.pending(t.root) and t.runner.record.marker.exists()
                assert (t.valve[1],t.valve[2],t.valve[31])==(8,8,0)
                assert [t.pump[k] for k in (3,4,7,8,31)]==[BAD,0,speed,0,0]
                assert not any(tx0[1]!=3 for _,tx0,_ in wire[next(i for i,(d,t0,r0) in enumerate(wire) if d==P and t0==q.TX_STOP)+1:])
                four=latest_four(wire,speed)
                assert len(stamped)==1 and len(wire)-stamped[0][1]>=28
                assert 4.9999<=t.t-began<8.0001
                assert len(seq)>7 and seq.count(BAD)>=3 and seq.count(0)>=2
                homed=True
                home_time=t.t
                t.rig.frames.append((p,tx))
                rx=b'' if scenario=='lost-echo' else tx
            else:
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
                t.t+=lag
            if stopped and not homed and p==P and tx==read(7):
                if began is None and after>0 and t.pump[3]==BAD:
                    began=t.t
                if (began is not None and t.t>=began+5 and not stamped and t.pump[3]==BAD
                        and wire[-2][:2]==(P,q.modbus.read_request(128,27,5))):
                    crossing.append([len(wire),round(1000*(t.t-began))])
                if fired and final==inject_at:
                    if fault=='drop': rx=b''
                    elif fault=='crc': rx=rx[:-1]+bytes([rx[-1]^1])
                    elif fault=='stale': t.t+=.9
            ticks.append(t.t)
            wire.append((p,tx,rx))
            return rx
        t.rig.on_read=readback
        t.rig.reply=reply
        should_home=(not fault and scenario not in ('final-clear','fourth-clear','intent-clear','rapid-clear'))
        success=(not fault and scenario not in ('lost-echo','still-bad','post-alternate'))
        t.runner.start(t.project,t.acks,x1_check=t.check)
        t.runner.thread.join(15)
        s=t.runner.snapshot()
        assert not t.runner.thread.is_alive()
        expected='completed' if success else 'stopped' if fault=='cancel' else 'fault'
        assert s['state']==expected,(s['state'],s.get('error'),seq,final_clock,post,t.t-began)
        assert fired==bool(fault) and stopped and homed==should_home and n==2,(seq,final_clock,homed,s.get('error'))
        assert [(p,tx) for p,tx,rx in wire]==t.rig.frames
        assert t.runner.record.marker.exists()==s['recoveryRequired']==(not success)
        assert not s['physicalStopConfirmed']
        writes=[(V,2,7),(P,7,2),(P,4,100),(V,2,8),(P,7,speed),(P,4,0)]*2+[q.STOP]+[q.HOME]*int(homed)
        assert t.commands==writes,(t.commands,writes)
        log=t.runner.record.read(s['runId'])
        reviews=[e for e in log['events'] if e.get('kind')=='automatic_zero_review']
        homes=[e for e in log['events'] if e.get('kind')=='automatic_p8_home']
        intents=[e for e in log['events'] if e.get('kind')=='automatic_p8_home_intent']
        assessments=[e for e in log['events'] if e.get('kind')=='automatic_p8_assessment']
        assert len(stamped)==len(assessments)==1
        assert len(intents)<=1 and len(reviews)==int(success) and len(homes)==int(success and homed)
        if scenario.startswith('intent-'):
            assert len(intents)==int(scenario=='intent-home')
            assert not intents or log['events'].index(intents[0])>log['events'].index(assessments[0])
        if success:
            assert log['archiveState']=='complete' and not q.service_guard.pending(t.root)
            pairs=q.check_six(wire,milestones,8,speed,homed)
            assert pairs[-6:]==[[0,0]]*6
            assert reviews[0]['volumeConfirmed'] is False and reviews[0]['portId']==8
            assert reviews[0]['strokeIndex']==4 and reviews[0]['level']==2
            monitor=reviews[0]['evidence']['p8Monitoring']
            a=monitor['finalAssessment']
            assert a['windowMs']==3000 and 0<a['observations']<=16
            assert 5000<=a['elapsedBeforeMs']<=5500 and a['relapses']>=2
            assert s.get('autoP8HomeCount',0)==int(homed)
            if homed:
                assert [v['raw'] for v in homes[0]['atWrite']]==four
        else:
            assert not milestones and log['archiveState']=='incomplete'
            assert not s.get('autoP8HomeCount')
            if homed:
                assert q.service_guard.pending(t.root)
                assert s.get('autoP8HomeUnconfirmed')
            t.runner.shutdown()
            reopened=q.executor.Runner(storage=t.root,clock=lambda:t.t,app_version=q.VERSION)
            try:
                state=reopened.snapshot()
                assert state['recoveryRequired'] and bool(state.get('autoP8HomeUnconfirmed'))==q.service_guard.pending(t.root)
                assert t.commands==writes
            finally:
                reopened.shutdown()
        return [s['state'],int(homed),round((home_time-began)*1000) if homed else 0,
                len(wire),q.sha([(p,tx.hex(),rx.hex()) for p,tx,rx in wire]), q.alternating_tail(wire,ticks,8,speed) if scenario=='post-alternate' else None,crossing]


def cases():
    for speed,prior,lag,first in itertools.product((1,2),(0,1,2),(.015,.024,.03,.035),(True,False)):
        yield 'continuous',(speed,prior,lag,first,'alternate')
    for speed,first,pattern in itertools.product((1,2),(True,False),
            ('final-clear','fourth-clear','last-relapse','lost-echo','still-bad','post-alternate')):
        yield 'after-window',(speed,1,.024,first,pattern)
    for speed,lag,pattern in itertools.product((1,2),(.015,.024,.03,.035),
                ('intent-home','intent-clear','rapid-clear')):
        yield 'intent-or-clear',(speed,2,lag,True,pattern)
    for speed,at,fault in itertools.product((1,2),(1,2,3,4),FAULTS):
        yield 'guards',(speed,1,.024,True,'cold',at,fault)


def shard(i):
    results=[]
    for name,row in list(cases())[i::4]:
        try:results.append((name,run(*row)))
        except Exception:
            print('P8 guard case',name,row,file=sys.stderr)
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
    print(q.VERSION,'virtual RTU only. Original P8 wash, opted in. Second discharge.')
    print('Continuous 0/0 plus 26844/0 alternation. Both phases, 0/1/2 uL prior position, 60/120 uL/min.')
    print('Synthetic additional exchange times in seconds: 0.015, 0.024, 0.030, 0.035.')
    total=0
    for name in ('continuous','after-window','intent-or-clear','guards'):
        data=[s for key,s in rows if key==name]
        if not data:continue
        total+=len(data)
        print('PASS',name,len(data),'completed',sum(s[0]=='completed' for s in data),
              'held',sum(s[0]=='fault' for s in data),'stopped',sum(s[0]=='stopped' for s in data),
              'HOME writes',sum(s[1] for s in data))
        late=[t0[-1] for t0 in data if t0[-1]]
        assert len(late)=={'continuous':24,'after-window':24,'intent-or-clear':12,'guards':112}[name]
        assert all(len(stamps)==1 and 5000<=stamps[0][1]<5500 for stamps in late)
        print('Late 26844 in six before assessment',name,len(late))
        if name=='continuous':
            times=[s[2] for s in data]
            print('First bad post-STOP motion reply to single HOME send in virtual ms:',min(times),'to',max(times))
    print('Guard faults at each of four final probes:',', '.join(FAULTS))
    assert total==len(list(cases()))
    print('PASS',total,'virtual runs. Checked exact writes and locks.')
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
            assert all(a[0]==b[0] for a,b in pairs)
            same=sum(a[1][:2]+a[1][3:]==b[1][:2]+b[1][3:] for a,b in pairs)
            print('Ordered wire replies/requests and outcomes identical to 0.7.13:',same,'of',len(rows))
            assert same==204 and len(rows)==208
            ordered=[row for i in range(4) for row in list(cases())[i::4]]
            for ((ka,a),(kb,b)),(name,arg) in zip(pairs,ordered,strict=True):
                assert ka==kb==name
                if arg[4]=='post-alternate':
                    assert a[:3]==b[:3] and a[:2]==['fault',1] and a[3]==b[3]+9
                    assert a[5] and a[5:]==b[5:]
                else:
                    assert a==b
            print('PASS 4 post-HOME constant alternations. Same frames through 4480 ms; final 17 FC03 became 8. Both locked.')
            print('PASS all 172 late relapses qualified for the existing oscillation check. Original timing and HOME behavior retained.')
            print('All terminal outcomes and HOME counts unchanged on this alternation suite.')


if __name__=='__main__':
    main()
