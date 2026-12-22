"""Late fault injections on a virtual, opted-in P8 wash. Requires matrix714.py.

From a directory containing v0714/tests, run with Python 3.12:
    python -B v0714/audit/guard714.py v0713 guard-baseline.json
    python -B v0714/audit/guard714.py v0714 guard-baseline.json
The last argument can also name the extracted payload's parent named v0714.
All simulation I/O is in process. No physical volume or stop is established.
"""
import itertools
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import matrix714 as q
REPORT = sys.argv.pop() if len(sys.argv)>2 and sys.argv[-1].endswith('.json') else None

assert __debug__
P,V=q.P,q.V
FAULTS=('valve-port','valve-target','valve-alarm','pump-alarm','pump-speed',
        'motion','moving-bad','target-bad','other-bad','nonzero',
        'missing','crc','stale-bad','cancel')
# Read 1 is a zero, 2 is a relapse. Read 3 is a fresh observation,
# 4-6 the new first group, 7-9 the independent final group.
STAGES={2:'first probe after relapse',3:'first fresh round',8:'last fresh round'}


def run(speed,post,trigger,fault):
    discharge=prior=step=0
    stopped=homed=armed=fired=False
    with q.rig(8,speed,True) as t:
        original=t.rig.reply
        wire=[]
        marks=q.capture_review(t.runner,wire)
        def set_pump(raw,motion=0):
            t.pump.update({3:raw,4:0,7:speed,8:motion})
        def read(port,reg,n):
            nonlocal prior,step
            if discharge!=2 or port!=P or reg!=3:
                return
            assert n==2
            if not stopped:
                prior+=1
                set_pump(1 if prior==1 else 26844,1)
            elif post and not homed:
                set_pump(26844)
            elif not armed:
                step+=1
                set_pump(26844 if step==2 else 0)
        def inject():
            nonlocal fired
            fired=True
            set_pump(0)
            if fault=='valve-port': t.valve.update({1:1,2:1})
            elif fault=='valve-target': t.valve[2]=1
            elif fault=='valve-alarm': t.valve[31]=1
            elif fault=='pump-alarm': t.pump[31]=1
            elif fault=='pump-speed': t.pump[7]=3-speed
            elif fault=='motion': t.pump[8]=1
            elif fault=='moving-bad': set_pump(26844,1)
            elif fault=='target-bad': t.pump.update({3:26844,4:1})
            elif fault=='other-bad': t.pump[3]=26843
            elif fault=='nonzero': t.pump[3]=1
            elif fault=='cancel': t.runner.stop()
            else:
                assert fault in ('missing','crc','stale-bad')
                t.pump[3]=26844
                fired=False
        def reply(port,tx):
            nonlocal discharge,stopped,homed,armed,fired
            if port==P and tx==q.TX_HOME:
                assert post and stopped and not homed and not armed
                assert q.service_guard.pending(t.root) and t.runner.record.marker.exists()
                assert (t.valve[1],t.valve[2])==(8,8)
                homed=True
                t.rig.frames.append((port,tx))
                rx=tx
            else:
                rx=original(port,tx)
                if port==P and tx==q.modbus.write_request(128,4,0):
                    discharge+=1
                if port==P and tx==q.TX_STOP:
                    assert not stopped and not homed
                    stopped=True
            if discharge==2:
                t.t+=.024
            if stopped and post==homed and port==P and tx==q.modbus.read_request(128,7,2):
                if armed and not fired:
                    if fault=='crc': rx=rx[:-1]+bytes([rx[-1]^1])
                    elif fault=='missing': rx=b''
                    elif fault=='stale-bad': t.t+=.9
                    else: raise AssertionError(fault)
                    fired=True
                elif not armed and step==trigger:
                    armed=True
                    inject()
            wire.append((port,tx,rx))
            return rx
        t.rig.on_read=read
        t.rig.reply=reply
        status=t.execute(state='stopped' if fault=='cancel' else 'fault')
        assert armed and fired and stopped and homed==post and discharge==2
        assert not marks and status['recoveryRequired'] and t.runner.record.marker.exists()
        assert q.service_guard.pending(t.root)==post
        assert not status['physicalStopConfirmed']
        expected=[(V,2,7),(P,7,2),(P,4,100),(V,2,8),(P,7,speed),(P,4,0)]*2
        assert t.commands==expected+[q.STOP]+([q.HOME] if post else [])
        assert [(p,tx) for p,tx,rx in wire]==t.rig.frames
        log=t.runner.record.read(status['runId'])
        assert log['archiveState']=='incomplete' and not log['summary'].get('autoP8HomeCount')
        assert [e['strokeIndex'] for e in log['events'] if e.get('kind')=='stroke_verified']==[1,2,3]
        count=len(wire)
        t.runner.shutdown()
        restarted=q.executor.Runner(storage=t.root, clock=lambda:t.t, app_version=q.VERSION)
        try:
            state=restarted.snapshot()
            assert state['recoveryRequired'] and bool(state.get('autoP8HomeUnconfirmed'))==post
            assert count==len(wire)
        finally:
            restarted.shutdown()
        return [count,q.sha([(p,tx.hex(),rx.hex()) for p,tx,rx in wire])]


def shard(target):
    results=[]
    for case in itertools.product((1,2),(False,True),STAGES,FAULTS):
        if case[:2]!=target: continue
        try: results.append(run(*case))
        except Exception:
            print('Late guard case',case,file=sys.stderr)
            raise
    return results


if __name__=='__main__':
    if len(sys.argv)>2:
        print(json.dumps(shard((int(sys.argv[2]),bool(int(sys.argv[3]))))))
    else:
        def execute(key):
            return json.loads(subprocess.check_output([sys.executable,'-B',str(Path(__file__).resolve()),
                              str(q.base),str(key[0]),str(int(key[1]))]))
        keys=list(itertools.product((1,2),(False,True)))
        with ThreadPoolExecutor(max_workers=4) as pool:
            data=list(pool.map(execute,keys))
        print('Virtual RTU, no hardware. Each scenario: second discharge, original P8, 1/0 then 26844/0.')
        print('After STOP or HOME: 0/0 then 26844/0. Inject a counterexample during the read-only retry.')
        print('Faults:',', '.join(FAULTS))
        for (speed,post),rows in zip(keys,data,strict=True):
            assert len(rows)==len(STAGES)*len(FAULTS)
            for stage in STAGES.values():
                print('PASS',len(FAULTS),'cases',speed*60,'uL/min',stage,'no continuation, STOP 1 HOME',int(post))
        print('PASS',sum(map(len,data)),'cases including cancellation. Correct pending state and lock even after restart.')
        rows=[item for sub in data for item in sub]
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
                assert same==len(rows)==168
