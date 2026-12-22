"""V0710/V0711 comparative RTU regression; no serial backend or real hardware.

Run python -B v0711/audit/replay0711.py v0711 from a private directory
with v0710/ and v0711/ extracted source trees, matrix711.py alongside this
script, and the original V077 wash trace at upload/dispense-000004.json.
An extracted Windows payload's parent named v0711 is also accepted.
Real: 120 V077 exchanges (including extra pre-STOP rows), singleton anomaly,
two moving zeros, STOP, later position and motion. Projected: the same
complete samples in order under paired polling, arbitrary full workflow,
timings, missing words at impact and all later behavior. Not a dose test.
"""
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile
import gc
import hashlib
import json
import statistics
import subprocess
import sys

if not __debug__:
    raise RuntimeError("Assertions must be enabled.")
base=Path(sys.argv[1] if len(sys.argv)>1 else "v0711").resolve()
assert base.name in ("v0710","v0711")
expected="0.7.10" if base.name=="v0710" else "0.7.11"
sys.path[:0]=[str(base/"payload/app"),str(base/"payload/vendor"),str(Path(base.name,"tests").resolve())]
from desktop import VERSION
import executor
import modbus
import bundle077
import run_record
import service_guard
import test_settled067 as recipes
import test_loop073 as mock
if len(sys.argv)==1:
    sys.argv.append(str(base))
from matrix711 import capture_review, check_six
assert VERSION==expected
assert all(Path(m.__file__).resolve().is_relative_to(base) for m in (executor,modbus,bundle077,run_record,service_guard))
PUMP,VALVE="COM4","COM5"
STOP=(PUMP,8,0)
HOME=(PUMP,4,65535)
TX_HOME=modbus.write_request(128,4,65535)
TX_STOP=modbus.write_request(128,8,0)
BAD=(26844,0,2,0)
def decode(v):
    return int.from_bytes(v,"big")


def evidence():
    """Do not combine the independent wash sidecar with another run's JSON."""
    tail=json.loads(Path("upload/dispense-000004.json").read_bytes())
    digest=tail.pop("sha256")
    assert digest==hashlib.sha256(run_record.encoded(tail)).hexdigest()
    assert tail['appVersion']=='0.7.7' and tail['phase']=='wash'
    assert tail['windowMs']==5000 and not tail['captureIssue'] and tail['outcome']=='fault'
    assert (tail['strokeIndex'],tail['portId'],tail['fromUl'],tail['requestedUl'],tail['flowUlMin'])==(4,8,100,0,120)
    assert (len(tail['preStopTrace']),len(tail['wireTrace']))==(8,112)
    frames=tail['preStopTrace']+tail['wireTrace']
    assert [r['seq'] for r in frames]==list(range(7437,7557))
    values={}
    prior=[]
    partial=[]
    post=[]
    time=defaultdict(list)
    for row in frames:
        n=row['seq']
        p=row['port']
        request,response=(bytes.fromhex(row[k]) for k in ('txHex','rxHex'))
        assert not modbus.crc16(request) and not modbus.crc16(response)
        assert row['result']=='ok' and row['endOffsetNs']<=0
        assert (row['endOffsetNs']>=-5000000000)==(n>=7445)
        r,count=decode(request[2:4]),decode(request[4:6])
        words=modbus.decode_response(request,response)
        time[p,request].append(row['elapsedUs']/1.e6)
        values[n]=(r,count,words)
        if request[1]==6:
            assert (n,p,request,response)==(7549,PUMP,TX_STOP,TX_STOP)
            assert partial==[26844]
            partial=[]
        elif r==27 and count==5:
            assert words[-1]==0
        elif p==VALVE and r==1:
            assert words==[8,8]
        elif p==PUMP and r in (3,4,7,8):
            if n in (7551,7553):
                assert r==8 and words==[0]
                continue
            assert r==(3,4,7,8)[len(partial)] and count in (1,2)
            partial.extend(words)
            if len(partial)==4:
                (prior if n<7549 else post).append(tuple(partial))
                partial=[]
    assert len(prior)==23 and not partial
    assert all(v[1:]==(0,2,1) for v in prior)
    assert prior[-2:]==[(0,0,2,1)]*2
    assert values[7547]==(3,1,[26844])
    assert values[7551]==values[7553]==(8,1,[0]) and post==[BAD]
    return prior,{k:statistics.median(v) for k,v in time.items()}

SAMPLES,PROFILE=evidence()


@dataclass(frozen=True)
class Relapse:
    # B = 26844/0, Z = 0/0. Repeat the last character or cycle if requested.
    pre: str
    post: str=''
    locked: bool=False
    cycle: bool=False

    def value(self,sequence,index):
        assert index>0 and sequence
        return sequence[(index-1)%len(sequence) if self.cycle else min(index,len(sequence))-1]


ADDED={
    **{f'pre-bad-{i}':Relapse('Z'*(i-1)+'BZ') for i in range(2,7)},
    **{f'post-bad-{i}':Relapse('B','Z'*(i-1)+'BZ') for i in range(1,8)},
    'pre-repeat':Relapse('ZBZBZBZ'),
    'post-repeat':Relapse('B','ZBZBZBZ'),
    'pre-burst':Relapse('ZZBBZ'),
    'post-burst':Relapse('B','ZZBBBBZ'),
    'pre-to-home':Relapse('ZB','Z'),
    'both-repeat':Relapse('ZBZB','ZBZBZ'),
    # Last pre-write read clears after intent was saved. It is possible
    # to relapse after that point without a HOME having crossed the wire.
    'intent-clear':Relapse('BBBBZBZ'),
    'intent-to-home':Relapse('BBBBZB','ZZBZ'),
    'pre-alternate':Relapse('ZB',locked=True,cycle=True),
    'post-alternate':Relapse('B','ZB',locked=True,cycle=True),
}


@contextmanager
def rig(route,consent,speed):
    gc.collect()
    fixture=mock.PerDispense()
    try:
        fixture.setUp()
        t=fixture.t
        t.runner.shutdown()
        t.root=t.root/"MicrowellFlow"
        t.runner=executor.Runner(storage=t.root, clock=lambda:t.t, app_version=VERSION)
        fixture.addCleanup(t.runner.shutdown)
        t.runner.wait=t.advance
        t.rig.on_read=None
        t.rig.filter=lambda p,r,q,a:a
        # Keep #4 as the faulting discharge and include later strokes that
        # can only run following a successful automatic review.
        wash=recipes.wash(100,3 if route==8 else 1)
        wash['flowUlMin']=60*speed
        dose=dict(recipes.infusion(name='chip',amount=80,line=20),flowUlMin=120)
        rinse=dict(recipes.wash(100,1,chip=True),id='rinse')
        t.project['steps']=[wash,dose,rinse]
        if consent:
            t.acks['autoP8Home']=True
        yield t
    finally:
        fixture.doCleanups()


def run(route,mode,consent=False):
    waveform=ADDED.get(mode)
    result=[]
    faults=[]
    hits=[]
    arm=False
    stopped=False
    homed=False
    count=order=0
    after=pre=0
    speed=1 if mode=='speed-one' else 2
    bad=(26844,0,speed,0)
    zero=(0,0,speed,0)
    timing=[]
    targets=(8,8,8,1,1) if route==8 else (8,1,1)
    sources=(7,7,7,2,7) if route==8 else (7,2,7)
    assert targets[1]==route
    attempted=consent and route==8 and mode in (
        'persistent','initial-rest','home-lost','home-stuck','home-alarm',
        'home-drift','home-stale','home-nonzero','home-lag','speed-one','home-speed','home-cancel',
        'prior-idle','last-one','last-two','home-final-relapse','home-relapse','home-moving')
    recovered=attempted and mode in ('persistent','initial-rest','home-lag','speed-one','prior-idle','last-one','last-two')
    cleared=mode in ('spontaneous','early-clear','last-clear')
    if waveform:
        assert consent and route==8
        attempted=bool(waveform.post)
        recovered=attempted and not waveform.locked
        cleared=not attempted and not waveform.locked
    success=mode in ('normal','one-loss') or recovered or cleared
    terminal='completed' if success else 'stopped' if mode.endswith('-cancel') else 'fault'
    path=SAMPLES if mode!='last-one' else SAMPLES[:-2]
    if mode in ('last-two','last-three'):
        path=[row for row in SAMPLES if row[0]>=(2 if mode=='last-two' else 3)]
    if mode=='first-hit':
        path=[]
    if mode=='prior-idle':
        path=SAMPLES[:-2]+[zero]
    with rig(route,consent,speed) as t:
        original=t.rig.reply
        milestones=capture_review(t.runner,result)
        stream=[[],[]]
        # Independent virtual clock at each transmitted position query and
        # each completed motion read. The latter gives the time at which a
        # stopped 26844/0 first becomes actionable in this simulated phase.
        positions=[[],[]]
        motions=[[],[]]
        def pump(words):
            t.pump.update(dict(zip((3,4,7,8),words)))
        def read(p,r,k):
            nonlocal order,after,pre
            if not arm or p!=PUMP or r!=3:
                return
            if homed:
                after+=1
                if waveform and not milestones:
                    x=waveform.value(waveform.post,after)
                    stream[1].append(x)
                    positions[1].append(t.t)
                    pump(bad if x=='B' else zero)
                if mode in ('home-lag','home-moving'):
                    pump((1,0,2,1) if after==1 or mode=='home-moving' else zero)
                if (mode=='home-relapse' and after==3) or (mode=='home-final-relapse' and after==7):
                    pump(bad)
            elif stopped:
                pre+=1
                if waveform and not milestones:
                    x=waveform.value(waveform.pre,pre)
                    stream[0].append(x)
                    positions[0].append(t.t)
                    pump(bad if x=='B' else zero)
                if mode=='early-clear' and pre==3 or mode=='last-clear' and pre==5:
                    pump(zero)
            else:
                order+=1
                if order<=len(path):
                    current,target,_,moving=path[order-1]
                    words=(current,target,speed,moving)
                elif mode in ('normal','one-loss','two-loss','crc'):
                    words=zero
                else:
                    hits.append(k)
                    words=(26844,0,speed,int(mode!='initial-rest'))
                pump(words)
        def reply(p,tx):
            nonlocal arm,order,count,stopped,homed
            r,k=decode(tx[2:4]),decode(tx[4:6])
            if tx[1]==6:
                if p==PUMP and tx==TX_HOME:
                    # Add a single special write to the synthetic device
                    # contract. It models an echo separately from position.
                    t.rig.frames.append((p,tx))
                    assert arm and consent and route==8 and stopped and not homed
                    assert (t.valve[1],t.valve[2],t.valve[31])==(8,8,0)
                    assert tuple(t.pump[i] for i in (3,4,7,8))==bad and not t.pump[31]
                    assert t.runner.record.marker.exists()
                    assert service_guard.pending(t.root)
                    marker=json.loads((t.root/service_guard.PENDING).read_bytes())
                    assert marker['runId']==t.runner.status['runId'] and marker['strokeIndex']==4
                    assert marker['action']=='home' and marker['port']==8 and marker['startRaw']==26844
                    homed=True
                    if mode!='home-stuck':
                        pump((1,0,2,0) if mode=='home-nonzero' else zero)
                    if mode=='home-alarm':
                        t.pump[31]=1
                    if mode=='home-drift':
                        t.valve.update({1:1,2:1})
                    if mode=='home-speed':
                        t.pump[7]=1
                    if mode=='home-cancel':
                        t.runner.stop()
                    ack=b'' if mode=='home-lost' else tx
                else:
                    ack=original(p,tx)
                    if (p,r,k)==(PUMP,4,0):
                        count+=1
                        arm=(count==2)
                        if arm:
                            assert t.valve[1]==t.valve[2]==route
                    elif (p,r,k)==STOP:
                        assert not stopped and not homed
                        stopped=True
                        pump(zero if mode in ('spontaneous','two-loss','crc') else bad)
                        if mode=='stop-lost':
                            ack=b''
                        elif mode=='stop-moving':
                            t.pump[8]=1
                        elif mode=='stop-alarm':
                            t.pump[31]=12
                        elif mode=='stop-drift':
                            t.valve[1]=t.valve[2]=7
                        elif mode=='stop-speed':
                            t.pump[7]=1
                        elif mode=='stop-target':
                            t.pump[4]=1
                        elif mode=='stop-valarm':
                            t.valve[31]=1
                        elif mode=='stop-cancel':
                            t.runner.stop()
                    else:
                        arm=False
            else:
                ack=original(p,tx)
                if arm and not stopped and p==PUMP and order==len(path)+1 and r==3:
                    if mode in ('one-loss','two-loss'):
                        ack=b''
                    elif mode=='crc':
                        ack=ack[:-1]+bytes((ack[-1]^1,))
                elif arm and not stopped and p==PUMP and mode=='two-loss' and order==len(path)+2 and r==4:
                    ack=b''
                if arm and homed and p==PUMP and r==3 and mode=='home-stale':
                    t.t+=.9
                if arm and hits and not stopped and p==PUMP and r==3 and mode=='late-hit':
                    t.t+=.9
            if arm:
                t.t+=PROFILE.get((p,tx),.024)+.004 if ack else .110
            if waveform and arm and stopped and not milestones and (p,tx[1],r,k)==(PUMP,3,7,2):
                motions[int(homed)].append(t.t)
            if not ack or (mode=='crc' and modbus.crc16(ack)):
                faults.append((p,r,k))
            result.append((p,tx.hex(),ack.hex()))
            return ack
        t.rig.on_read=read
        t.rig.reply=reply
        old=t.runner.wait
        def wait(seconds):
            timing.append(round(seconds,5))
            old(seconds)
        t.runner.wait=wait
        try:
            s=t.execute(state=terminal)
        except Exception:
            print('FAIL',route,mode,consent,'writes',t.commands,'hits',hits,'errors',t.runner.status.get('error'),
                  t.runner.status.get('postStopReview',{}).get('state'),'last 8',result[-8:],file=sys.stderr)
            raise
        expected_count=len(targets) if success else 2
        assert count==expected_count and homed==attempted,(mode,count,t.commands)
        assert len(result)==len(t.rig.frames)
        assert [p for p,tx,rx in result]==[p for p,tx in t.rig.frames]
        assert [tx for p,tx,rx in result]==[tx.hex() for p,tx in t.rig.frames]
        assert s['recoveryRequired'] is (not success)
        assert t.runner.record.marker.exists() is (not success)
        assert service_guard.pending(t.root) is (attempted and not recovered)
        if mode=='home-moving':
            assert after>300
        assert s['physicalStopConfirmed'] is False
        assert order>len(path)
        assert t.commands.count(STOP)==int(mode not in ('normal','one-loss'))
        assert t.commands.count(HOME)==int(attempted)
        if success and stopped:
            frames=[(p,bytes.fromhex(q),bytes.fromhex(a)) for p,q,a in result]
            check_six(frames,milestones,route,speed,homed)
        if waveform:
            seen=[''.join(part) for part in stream]
            assert seen[0].startswith(waveform.pre) and seen[1].startswith(waveform.post),(mode,seen)
            for seq,begin,end in zip(seen,positions,motions,strict=True):
                if 'B' in seq:
                    first=seq.index('B')
                    assert len(begin)==len(seq) and len(begin)-len(end) in (0,1)
                    assert len(begin)-first<=65 and begin[-1]-end[first]<5,(mode,seq,begin,end)
            if success:
                assert seen[int(homed)].endswith('Z'*6)
            else:
                assert not milestones and len(seen[int(homed)])>=4,(mode,seen)
        # Check EVERY write. This detects added targets, switches into P8,
        # valve retries, doses and speed changes, including silent writes.
        expected_writes=[]
        for i,(src,dst) in enumerate(zip(sources[:expected_count],targets[:expected_count])):
            expected_writes.extend([(VALVE,2,src),(PUMP,7,2),(PUMP,4,100),
                                   (VALVE,2,dst),(PUMP,7,speed if dst==8 else 2),(PUMP,4,0)])
            if i==1:
                if stopped:expected_writes.append(STOP)
                if homed:expected_writes.append(HOME)
        assert t.commands==expected_writes,(mode,t.commands)
        if mode in ('one-loss','two-loss','crc'):
            assert faults==[(PUMP,3,2)]+([(PUMP,4,1)] if mode=='two-loss' else []),faults
        elif mode!='normal':
            assert hits==([2,2] if mode=="initial-rest" else [2]),(mode,hits)
        if attempted:
            h=next(i for i,(p,tx,rx) in enumerate(result) if tx==TX_HOME.hex())
            k=next(i for i,(p,tx,rx) in enumerate(result) if tx==TX_STOP.hex())
            assert h>k and {bytes.fromhex(q)[1] for p,q,a in result[k+1:h]}=={3}
            assert sum(p==PUMP and q==modbus.read_request(128,8,1).hex() for p,q,a in result[k+1:h])>=2
            assert sum(p==VALVE and q==modbus.read_request(128,1,2).hex() for p,q,a in result[k+1:h])>=1
            if recovered:
                nxt=next(i for i,(_,q,_) in enumerate(result[h+1:],h+1) if bytes.fromhex(q)[1]==6)
                # No post-home resumption until fresh paired zeros, stopped
                # motion and original outlet have all been checked again.
                for role,reg,pair in [(PUMP,3,[0,0]),(PUMP,7,[speed,0]),(VALVE,1,[8,8])]:
                    q=modbus.read_request(128,reg,2)
                    n=sum(p==role and req==q.hex() and modbus.decode_response(q,bytes.fromhex(rx))==pair
                          for p,req,rx in result[h+1:nxt])
                    assert n>=6,(mode,role,reg,n)
        if mode=='early-clear':
            assert pre>=3
        if mode=='last-clear':
            assert pre>=5
        log=t.runner.record.read(s['runId'])
        assert log['archiveState']==('complete' if success else 'incomplete')
        assert log['acknowledgements'].get('autoP8Home',False) is consent
        assert 'autoP8Home' not in log['projectSnapshot']
        events=[e for e in log['events'] if e.get('kind')=='automatic_p8_home']
        verified=[e for e in log['events'] if e.get('kind')=='stroke_verified']
        assert [e["strokeIndex"] for e in verified]==list(range(1,1+(2*expected_count if success else 3)))
        if recovered:
            assert len(events)==1 and log['summary']['autoP8HomeCount']==1,events
            assert events[0]['strokeIndex']==4 and events[0]['volumeConfirmed'] is False
            assert events[0]['finalReview']['samples']==3 and events[0]['p8Endpoint']['positionUl']==path[-1][0]
            assert s["lastCompletedStepId"]=="rinse"
        else:
            assert not log["summary"].get('autoP8HomeCount')
        if mode=='last-clear':
            assert sum(e.get('kind')=='automatic_p8_home_skipped' for e in log['events'])==1
        with ZipFile(bundle077.location(t.runner.record,s['runId'])) as z:
            idx=json.loads(z.read('index.json'))
            assert idx['completeCapture'] and idx['expectedDispenses']==idx['capturedDispenses']==expected_count
            assert idx['archiveState']==log['archiveState']
            focus=json.loads(z.read('dispense-000004.json'))
            assert focus['portId']==route and focus['flowUlMin']==60*speed and focus['fromUl']==100
            assert focus['outcome']==(terminal if not success else 'reviewed' if recovered or cleared else 'verified')
            snap=json.loads(z.read("run.json"))
            assert snap['summary']==log['summary']
        if not success:
            previous=len(t.rig.frames)
            t.runner.shutdown()
            fresh=executor.Runner(storage=t.root, clock=lambda:t.t, app_version=VERSION)
            try:
                assert fresh.snapshot()["recoveryRequired"]
                if attempted:
                    assert log["summary"]["autoP8HomeUnconfirmed"] is True
                    assert fresh.snapshot()["autoP8HomeUnconfirmed"] is True
                    assert service_guard.pending(t.root)
                assert previous==len(t.rig.frames)
            finally:
                fresh.shutdown()
        return dict(route=route,mode=mode,state=s['state'],exchanges=len(result),writes=len(t.commands),
                    stop=t.commands.count(STOP),home=t.commands.count(HOME),recovered=recovered,
                    stream='/'.join(''.join(part) or '-' for part in stream),
                    wire=hashlib.sha256(json.dumps([result,timing]).encode()).hexdigest())


def reference():
    return [run(route,mode,False) for route in (8,1)
          for mode in ('normal','persistent','initial-rest','spontaneous','one-loss','two-loss','crc')]


def standard_qa():
    for route,modes in ((1,('persistent','initial-rest','spontaneous')),
                        (8,('normal','spontaneous','one-loss','two-loss','crc','last-one','stop-moving','stop-drift',
                            'stop-alarm','stop-lost','stop-speed','stop-target','stop-valarm','persistent','initial-rest',
                            'speed-one','stop-cancel','home-cancel','home-speed','home-lost','home-stuck','home-alarm',
                            'home-drift','home-stale','home-nonzero','home-lag','first-hit','last-two','last-three','home-final-relapse',
                            'late-hit','prior-idle','early-clear','last-clear','home-relapse','home-moving'))):
        for mode in modes:
            yield route,mode


if __name__=='__main__':
    if VERSION=='0.7.10':
        print(json.dumps((reference(),[run(port,mode,True) for port,mode in standard_qa()])))
    else:
        print('V0711 memory RTU on source or verified extracted modules. No physical I/O.',flush=True)
        print('Input V077 wash P8 100 uL 120 uL/min. SHA-256 verified. 120 transactions, 240 valid CRCs.')
        print('23 complete pre-STOP pump sets in order incl. two moving zeros. Hit only provided position.')
        print('Paired anomaly, timings, 60 uL/min, mock protocol, P1 and post-home behavior are simulations.')
        prior,previous=json.loads(subprocess.check_output([sys.executable,'-B',__file__,'v0710'],text=True))
        current=reference()
        assert prior==current,[(a,b) for a,b in zip(prior,current) if a!=b]
        for r in current:
            print('OFF PASS P{route} {mode:15} {state}   tuples {exchanges}   writes {writes}   STOP {stop}   HOME {home}   digest {wire}'.format(**r))
        print('PASS 14 opt-out cases with identical ordered RTU port, TX, RX and runner waits to V0710.')
        checks=[]
        for before,(route,mode) in zip(previous,standard_qa(),strict=True):
            r=run(route,mode,True)
            for key in ("route","mode","state","writes","stop","home","recovered"):
                assert before[key]==r[key],(mode,key,before[key],r[key])
            print('ON PASS P{route} {mode:15} {state}   writes {writes}   STOP {stop}   HOME {home}   recovered {recovered}   digest {wire}'.format(**r),flush=True)
            checks.append(r)
        assert len(checks)==39
        print('PASS',len(checks),'standard opt-in simulations. Auto-home only on originally P8 eligible wash discharge.')
        print('Additional synthetic sequences before / after HOME. Z = stopped 0/0. B = stopped 26844/0.')
        print('Trace up to review event or lock only. Includes any extra samples before six complete rounds.')
        for mode in ADDED:
            r=run(8,mode,True)
            print('ON PASS P8 {mode:15} {state}   STOP {stop}   HOME {home}   {stream}   digest {wire}'.format(**r),flush=True)
        print('PASS',len(ADDED),'additional P8 cases, including two unresolved alternations with expected lock.')
