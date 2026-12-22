"""From source/ run python -B v100/audit/reopen081.py v100. Memory RTU only."""
import sys,time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from ports714 import q, set_protocol, P, DISPENSE
from test_manual034 import NoDelayEvent
from desktop import startup081
assert __debug__ and q.VERSION=='1.0.0'

def run(port,speed,phase):
    with q.rig(port,speed,False) as t:
        set_protocol(t,port,phase,speed)
        t.project['steps'].pop()  # no trailing wait
        active=stopped=False
        count=0
        def filt(p,reg,tx,rx):
            nonlocal active,stopped
            if p==P and tx==DISPENSE:active=True
            if p==P and tx==q.TX_STOP:stopped=True
            t.t+=.020
            return rx
        def before(p,r,width):
            nonlocal count
            if not active or p!=P or r!=3:return
            count+=1
            t.pump.update({3: (2,1,0,0,0,0,26844)[min(count-1,6)],4:0,7:speed,8:int(not stopped)})
        t.rig.filter=filt
        t.rig.on_read=before
        s=t.execute(state='fault')
        assert s.get('scheduleOutcome')=='ended_unverified',(port,phase,s.get('error'),s.get('postStopReview'),s.get('positionAnomaly'))
        t.runner.shutdown()
        cold=q.executor.Runner(storage=t.root,clock=lambda:t.t,app_version=q.VERSION)
        try:
            t.rig.on_read=None
            t.rig.filter=lambda p,r,tx,rx:rx
            t.pump.update({3:0,4:0,7:speed,8:0})
            at=len(t.rig.frames)
            args=(t.cfg,'isolated',t.root,cold,NoDelayEvent(),'en')
            with patch.object(q.modbus,'time',SimpleNamespace(monotonic=time.monotonic,sleep=lambda _:None)):
                result=startup081.inspect(args,t.project,lambda:True)
            assert isinstance(result,startup081.Released),(port,phase,result)
            assert not cold.snapshot()['recoveryRequired'] and not cold.record.marker.exists()
            assert len(t.rig.frames[at:])==66 and all(f[1]==3 for _,f in t.rig.frames[at:])
            ev=cold.archive(s['runId'])['recoveryEvents']
            assert len(ev)==1 and ev[0]['valvePort']==port and ev[0]['samples']==6
            print('PASS','P'+str(port),phase,speed*60,'uL/min, six rounds, zero writes.',flush=True)
        finally:cold.shutdown()
for port in range(1,9):
    for speed in (1,2):
        run(port,speed,'delivery' if port!=8 else 'wash')
print('PASS 16 simulated cold starts under validated test port roles. No hardware.')
