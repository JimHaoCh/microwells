"""P8 26844 regression matrix. No serial devices, network or private logs are needed.

Run with Python 3.12 and Tcl in a folder containing both extracted source trees.

    python -B v100/audit/matrix714.py v085 matrix085.json
    python -B v100/audit/matrix714.py qa100/unpacked/v100 matrix085.json

Historical comparison:
    python -B v0714/audit/matrix714.py v0713 matrix0713.json
    python -B v0714/audit/matrix714.py v0714 matrix0713.json
    python -B v0714/audit/matrix714.py extracted/v0714 matrix0713.json

The first command creates the local comparison data. The second/third compare
production modules against it. When using an extracted payload, run from the same
folder containing v0714/tests. Each process owns a separate memory transport and
uses a temporary directory. These fault injections are not measurements.
"""
import hashlib
import itertools
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys

if not __debug__:
    raise RuntimeError("Assertions must be enabled.")
base=Path(sys.argv[1]).resolve()
assert base.name in ('v0713','v0714','v080','v081','v082','v083','v084','v085','v100')
old=base.name=='v0713'
sys.path[:0]=[str(base/'payload/app'),str(base/'payload/vendor'),str(Path(base.name,'tests').resolve())]
from desktop import VERSION
import executor, modbus, service_guard
import test_loop073 as mock
import test_settled067 as recipes
assert VERSION=={'v0713':'0.7.13','v0714':'0.7.14','v080':'0.8.0','v081':'0.8.1','v082':'0.8.2','v083':'0.8.3','v084':'0.8.4','v085':'0.8.5','v100':'1.0.0'}[base.name]
assert all(Path(m.__file__).resolve().is_relative_to(base) for m in (executor,modbus,service_guard))
assert Path(mock.__file__).resolve().is_relative_to(Path(base.name,'tests').resolve())
P,V='COM4','COM5'
STOP, HOME = (P,8,0), (P,4,65535)
TX_HOME, TX_STOP = modbus.write_request(128,4,65535), modbus.write_request(128,8,0)
# V077 wash projection, prior 0/0 need not occur. The remaining states are
# synthetic, including both motion bits and post-STOP / post-return behavior.
PROFILE=(9,9,9,8,8,7,7,7,6,6,5,5,5,4,4,3,3,2,2,1,1,0,0)
MODES=('single','at-stop','late','persist','flap')


def sha(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True).encode()).hexdigest()


def alternating_tail(wire,ticks,port,speed):
    """With 24 ms transport and 80 ms pauses the 14th relapse is at 4.480 s.
    Validate all trailing requests and replies. Compare the digest of every
    preceding byte, including the relapse, against the other release.
    """
    pump=(P,27,[128,4,512,256,0])
    valve=(V,27,[128,4,1,256,0])
    route=(V,1,[port,port])
    pos=(P,3,[0,0])
    stopped=(P,7,[speed,0])
    probe=[valve,(V,29,[1]),route,pump,(P,29,[512]),pos,stopped]
    mismatch=[pump,(P,3,[26844,0]),stopped]
    cycle=probe+mismatch
    wanted=cycle+probe if old else [pump,pos,stopped,valve,route]+mismatch
    cut=len(wire)-len(wanted)
    start=cut-14*len(cycle)
    assert len(ticks)==len(wire) and start>=3
    assert abs(ticks[cut-1]-ticks[start-1]-4.480)<1e-6
    assert abs(ticks[-1]-ticks[start-1]-(5.048 if old else 4.732))<1e-6
    rows=mismatch+cycle*14+wanted
    for (p,tx,rx),(dev,reg,values) in zip(wire[start-3:],rows,strict=True):
        assert p==dev and tx==modbus.read_request(128,reg,len(values))
        assert modbus.decode_response(tx,rx)==values
    return [cut,sha([(p,tx.hex(),rx.hex()) for p,tx,rx in wire[:cut]])]


def capture_review(runner,wire):
    """Record cut points at success, before any ordinary next-stroke polls."""
    milestones=[]
    origin=runner.event
    def event(*args,**values):
        if values.get('kind') in ('automatic_zero_review','automatic_p8_home','automatic_p8_home_skipped'):
            milestones.append(len(wire))
        return origin(*args,**values)
    runner.event=event
    return milestones


def check_six(wire,milestones,route,speed,homed):
    """Inspect actual RTU responses, independent of the review's sample count."""
    start=next(i for i,(p,q,a) in enumerate(wire) if p==P and q==(TX_HOME if homed else TX_STOP))
    assert milestones and milestones[0]>start
    samples=wire[start+1:milestones[0]]
    assert all(q[1]==3 for p,q,a in samples)
    # Six complete, consecutive, independent readings, not six positions
    # collected elsewhere in the stroke or at the start of the next one.
    required=[(P,27,[128,4,512,256,0]),(P,3,[0,0]),(P,7,[speed,0]),
              (V,27,[128,4,1,256,0]),(V,1,[route,route])]
    decoded=[(p,int.from_bytes(q[2:4],'big'),modbus.decode_response(q,a)) for p,q,a in samples]
    assert decoded[-30:]==required*6,decoded[-30:]
    return [pair for port,reg,pair in decoded if port==P and reg==3]


@contextmanager
def rig(route, speed, consent):
    f=mock.PerDispense()
    try:
        f.setUp()
        t=f.t
        t.runner.shutdown()
        t.root=t.root/'MicrowellFlow'
        t.runner=executor.Runner(storage=t.root, clock=lambda:t.t, app_version=VERSION)
        f.addCleanup(t.runner.shutdown)
        t.rig.filter=lambda p,r,q,a:a
        t.runner.wait=t.advance
        wash=recipes.wash(100,3 if route==8 else 1)
        wash['flowUlMin']=60*speed
        dose=dict(recipes.infusion(name='chip',amount=80,line=20),flowUlMin=60*speed)
        rinse=dict(recipes.wash(100,1,chip=True),id='rinse')
        t.project['steps']=[wash,dose,rinse]
        if consent:
            t.acks['autoP8Home']=True
        yield t
    finally:
        f.doCleanups()


def run(route, speed, prior, prior_moving, hit_moving, mode, consent):
    active=stopped=homed=False
    n=index=hits=post=0
    began=None
    trace=[]
    wire=[]
    # Every case targets the second discharge. The preceding one completes
    # normally at P8; none of its zeros can count towards this discharge.
    path=[(v,0,speed,1) for v in PROFILE if v>prior]+[(prior,0,speed,prior_moving)]
    zero, bad = (0,0,speed,0), (26844,0,speed,0)
    src=(7,7,7,2,7) if route==8 else (7,2,7)
    dst=(8,8,8,1,1) if route==8 else (8,1,1)
    rates=(speed,speed,speed,speed,2) if route==8 else (speed,speed,2)
    assert dst[1]==route
    with rig(route,speed,consent) as t:
        original=t.rig.reply
        milestones=capture_review(t.runner,wire)
        def pump(words):
            t.pump.update(dict(zip((3,4,7,8),words)))
        def read(p,r,k):
            nonlocal index,hits,post
            if not active or p!=P or r!=3 or homed:
                return
            assert k==2
            if stopped:
                post+=1
                clear=(mode in ('single','at-stop') or mode=='late' and post>=2
                       or mode=='flap' and post!=2)
                pump(zero if clear else bad)
            elif index<len(path):
                pump(path[index])
                index+=1
            else:
                hits+=1
                if mode=='normal' or (mode=='single' and hits>1):
                    pump(zero)
                else:
                    pump((26844,0,speed,hit_moving))
        def reply(p,tx):
            nonlocal active,n,homed,stopped,began
            if p==P and tx==TX_HOME:
                t.rig.frames.append((p,tx))
                assert consent and route==8 and prior<=2 and mode=='persist'
                assert active and stopped and not homed and post>=4
                assert began is not None
                assert 5<=t.t-began<8
                # All four complete, stopped pairs must follow the
                # preceding read-only phase, not a reused old sample.
                assert len(wire)>=28
                for i,(dev,q,a) in enumerate(wire[-28:]):
                    port,reg,values=[(V,27,[128,4,1,256,0]),(V,29,[1]),(V,1,[8,8]),
                        (P,27,[128,4,512,256,0]),(P,29,[512]),(P,3,[26844,0]),(P,7,[speed,0])][i%7]
                    assert (dev,q)==(port,modbus.read_request(128,reg,len(values)))
                    assert modbus.decode_response(q,a)==values
                assert t.runner.record.marker.exists() and service_guard.pending(t.root)
                info=json.loads((t.root/service_guard.PENDING).read_bytes())
                assert info['runId']==t.runner.status['runId'] and info['strokeIndex']==4
                assert info['action']=='home' and info['port']==8 and info['startRaw']==26844
                assert (t.valve[1],t.valve[2],t.valve[31])==(8,8,0)
                assert tuple(t.pump[r] for r in (3,4,7,8))==bad and not t.pump[31]
                homed=True
                pump(zero)
                response=tx
            else:
                response=original(p,tx)
                if tx[1]==6:
                    if p==P and tx==modbus.write_request(128,4,0):
                        n+=1
                        active=n==2
                        if active:
                            assert t.valve[1]==t.valve[2]==route
                    elif p==P and tx==TX_STOP:
                        assert active and not stopped and not homed
                        stopped=True
                        pump(zero if mode in ('single','at-stop','flap') else bad)
                    else:
                        active=False
            if active:
                t.t+=.024
            if (not homed and stopped and post>0 and p==P and tx==modbus.read_request(128,7,2)
                    and t.pump[3]==26844 and began is None):
                began=t.t
            wire.append((p,tx,response))
            trace.append((p,tx.hex(),response.hex()))
            return response
        def wait(seconds):
            trace.append(('wait',round(seconds,7)))
            t.advance(seconds)
        t.runner.wait=wait
        t.rig.on_read=read
        t.rig.reply=reply
        t.runner.start(t.project,t.acks,x1_check=t.check)
        t.runner.thread.join(15)
        status=t.runner.snapshot()
        assert not t.runner.thread.is_alive()
        assert status['state'] in ('completed','fault'),status.get('error')
        success=status['state']=='completed'
        assert index==len(path) and hits and len(wire)==len(t.rig.frames), (index,hits,status.get('error'))
        assert [(p,tx) for p,tx,_ in wire]==t.rig.frames
        assert status['recoveryRequired']==t.runner.record.marker.exists()==(not success)
        assert status['physicalStopConfirmed'] is False and not service_guard.pending(t.root)
        assert n==(len(dst) if success else 2)
        # Exact ordered write comparison, including every new dose and valve
        # switch. A second attempt, repeat of a dose or compensation is a fault.
        writes=[]
        for i in range(n):
            writes.extend([(V,2,src[i]),(P,7,2),(P,4,100),(V,2,dst[i]),(P,7,rates[i]),(P,4,0)])
            if i==1:
                if stopped: writes.append(STOP)
                if homed: writes.append(HOME)
        assert t.commands==writes,(t.commands,writes)
        assert t.commands.count(STOP)==int(stopped)
        assert t.commands.count(HOME)==int(homed)
        if mode=='normal':
            assert success and not homed and not stopped
        if mode=='single':
            assert success and not homed
        qualifies=consent and route==8 and prior<=2
        if mode=='flap':
            assert stopped and not homed and success==qualifies
        if mode in ('persist','late') and (not consent or route!=8 or prior>2):
            assert stopped and not homed and not success
        if qualifies:
            assert success,(status.get('error'),status.get('postStopReview'))
        assert homed==(qualifies and mode=='persist')
        if homed:
            assert stopped
            h=next(i for i,(p,q,a) in enumerate(wire) if p==P and q==TX_HOME)
            st=next(i for i,(p,q,a) in enumerate(wire) if p==P and q==TX_STOP)
            assert st<h and all(q[1]==3 for p,q,a in wire[st+1:h])
            assert sum(p==P and q==modbus.read_request(128,8,1) and modbus.decode_response(q,a)==[0]
                       for p,q,a in wire[st+1:h])>=2
            for role,reg,pair in ((P,3,[26844,0]),(P,7,[speed,0]),(V,1,[8,8])):
                assert sum(p==role and q==modbus.read_request(128,reg,2) and modbus.decode_response(q,a)==pair
                           for p,q,a in wire[st+1:h])>=3
        if success and stopped:
            pairs=check_six(wire,milestones,route,speed,homed)
            if mode=='flap':
                assert pairs[:2]==[[0,0],[26844,0]] and pairs[2:]==[[0,0]]*(len(pairs)-2)
                assert len(pairs)>=8
            since=next(i for i,(p,q,a) in enumerate(wire) if p==P and q==(TX_HOME if homed else TX_STOP))
            nxt=next(i for i,(p,q,a) in enumerate(wire[since+1:],since+1) if q[1]==6)
            for role,reg,pair in ((P,3,[0,0]),(P,7,[speed,0]),(V,1,[route,route])):
                values=[modbus.decode_response(q,a) for p,q,a in wire[since+1:nxt]
                        if p==role and q==modbus.read_request(128,reg,2)]
                assert values[-6:]==[pair]*6,(role,reg,values)
        log=t.runner.record.read(status['runId'])
        assert log['archiveState']==('complete' if success else 'incomplete')
        assert log['acknowledgements'].get('autoP8Home',False) is consent
        assert 'autoP8Home' not in log['projectSnapshot']
        def events(kind):
            return [e for e in log['events'] if e.get('kind')==kind]
        assert [e['strokeIndex'] for e in events('stroke_verified')]==list(range(1,(2*n+1 if success else 4)))
        assert len(events('automatic_p8_home'))==int(homed)==log['summary'].get('autoP8HomeCount',0)
        assert len(events('automatic_zero_review'))==int(success and mode!='normal')
        if homed:
            a=events('automatic_p8_assessment')
            h=events('automatic_p8_home_intent')
            assert len(a)==len(h)==1 and log['events'].index(a[0])<log['events'].index(h[0])
            assert 5000<=a[0]['assessment']['elapsedBeforeMs']<=5500
            assert a[0]['assessment']['mode']=='persistent' and a[0]['assessment']['relapses']==0
            monitor=events('automatic_p8_home')[0]['p8Monitoring']
            assert monitor['finalAssessment']['observations']==4 and monitor['preHome']['observations']>=4
            assert monitor['verification']['phase']=='postHome'
        for e in events('automatic_zero_review')+events('automatic_p8_home'):
            assert e['strokeIndex']==4 and e['portId']==route and e['volumeConfirmed'] is False
            assert e['runId']==status['runId']
        if success:
            assert status['lastCompletedStepId']=='rinse'
        return [status['state'],int(stopped),int(homed),len(wire),sha(trace)]


def scenarios():
    for row in itertools.product((1,8),(1,2),(0,1,2,3,9),(0,1),(0,1),MODES,(False,True)):
        yield row
    for route,speed,ack in itertools.product((1,8),(1,2),(False,True)):
        yield (route,speed,1,1,1,'normal',ack)


def shard(index, count):
    rows=[]
    for row in list(scenarios())[index::count]:
        try:
            result=run(*row)
        except Exception:
            print('Matrix assertion failed on',VERSION,row,file=sys.stderr)
            raise
        rows.append([list(row),result])
    print(json.dumps(rows))


def show(rows):
    for ack in (True,False):
        subset=[r for r in rows if r[0][-1]==ack and r[0][-2]!='normal']
        print('P8 automatic permission',('ON' if ack else 'OFF'),len(subset),'fault-injection scenarios')
        for port in (8,1):
            for prior in (0,1,2,3,9):
                items=[v for k,v in subset if k[0]==port and k[2]==prior]
                assert len(items)==40
                print('P%d prior=%d/0' %(port,prior),'runs',len(items),'completed',sum(v[0]=='completed' for v in items),
                      'locked',sum(v[0]=='fault' for v in items),'STOPs',sum(v[1] for v in items),
                      'optical returns',sum(v[2] for v in items))
    print('Result digest', sha(rows))


def main():
    if sys.argv[2]=='--shard':
        shard(int(sys.argv[3]),int(sys.argv[4]))
        return
    baseline=Path(sys.argv[2])
    assert baseline.suffix=='.json'
    def task(index):
        return json.loads(subprocess.check_output(
            [sys.executable,'-B',str(Path(__file__).resolve()),str(base),'--shard',str(index),'4']))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results={tuple(k):v for piece in pool.map(task,range(4)) for k,v in piece}
    rows=[[list(k),results[k]] for k in scenarios()]
    assert len(rows)==len(results)==808
    print("P1 cases in this matrix lack two consecutive moving 0/0 pairs. Extended P1 cases use delivery714.py.")
    print(VERSION, 'virtual motion and serial I/O in temporary workspaces. No hardware.')
    print('400 inputs = 2 ports x 2 rates x 5 prior positions x 2 prior motion bits x 2 hit motion bits x 5 patterns.')
    print('single = one anomaly, at-stop = clear directly after STOP, late = clear after one more bad post-STOP pair,')
    print('persist = continuous 26844/0, flap = clear and relapse. 8 extra normal controls.')
    show(rows)
    if old or (VERSION in ('0.8.2','0.8.3','0.8.4','0.8.5') and not baseline.exists()):
        baseline.write_text(json.dumps(dict(version=VERSION,matrix=rows,digest=sha(rows))),encoding='utf-8')
        return
    prev=json.loads(baseline.read_bytes())
    if VERSION=='1.0.0':
        expected='0.8.5'
    elif VERSION=='0.8.5':
        expected='0.8.4'
    elif VERSION=='0.8.3':
        expected='0.8.3' if prev['version']=='0.8.3' else '0.8.2'
    else:
        expected='0.8.2' if VERSION=='0.8.2' and prev['version']=='0.8.2' else '0.7.13'
    assert prev['version']==expected and prev['digest']==sha(prev['matrix'])
    assert [k for k,v in prev['matrix']]==[k for k,v in rows]
    groups=Counter()
    exchanges=Counter()
    retested=Counter()
    retests=[]
    eligible=Counter()
    for (key,old_row),(_,current) in zip(prev['matrix'],rows,strict=True):
        route,speed,prior,prior_moving,hit_moving,mode,consent=key
        assert old_row==current,(key,old_row,current)
        if mode=='normal': group='normal'
        elif not consent: group='opt-out'
        elif route==1: group='P1 opt-in'
        elif prior>2: group='P8 outside window opt-in'
        else:
            group='P8 eligible opt-in'
            eligible[mode]+=1
            if mode=='flap':
                assert old_row[:3]==current[:3]==['completed',1,0]
                retested[prior]+=1
                if prior in (1,2):
                    retests.append((prior,speed*60,prior_moving,hit_moving))
        groups[group]+=1
        exchanges[group]+=current[3]
    for k in groups:
        print('PASS',groups[k],k,'runs identical status, ordered TX/RX, ports and waits,',exchanges[k],'exchanges.')
    print('P8 relapse verified again by prior position:',dict(sorted(retested.items())))
    assert retested=={0:8,1:8,2:8} and eligible=={mode:24 for mode in MODES}
    assert len(retests)==16 and set(retests)==set(itertools.product((1,2),(60,120),(0,1),(0,1)))
    print(f'Original 16 cases: STOP, 0/0, 26844/0, recovery. V{expected} and V{VERSION} both complete without HOME.')
    for index,(last,rate,motion,hit) in enumerate(sorted(retests),1):
        print('PASS %02d P8 prior=%d/0 rate=%d uL/min prior-motion=%d anomaly-motion=%d STOP=1 HOME=0 fresh-rounds=6 completed' %
              (index,last,rate,motion,hit))
    print('PASS all 24 eligible relapses incl. 16 above, six fresh complete rounds before publication and continuation.')
    assert groups=={'normal':8,'opt-out':400,'P1 opt-in':200,'P8 outside window opt-in':80,'P8 eligible opt-in':120}
    assert all(left[1][:3]==right[1][:3] for left,right in zip(prev['matrix'],rows,strict=True))
    print(f'PASS all 808 outcomes and write counts identical to V{expected}.')
    print('PASS 808 identical ordered TX/RX sequences, ports and waits.')
    print('PASS all 24 persistent eligible P8 cases waited at least five seconds from the stopped outlier before their single HOME in both versions.')
    print('PASS single-claim checks, receipt/lock checks and exact full write order in all 808 runs.')


if __name__=='__main__':
    main()
