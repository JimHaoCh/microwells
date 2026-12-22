"""Combined limits, simulated timestamps. From source/ run python -B v100/audit/bounds714.py qa100/unpacked/v100"""
from collections import Counter
import matrix714 as q
import sys
from pathlib import Path
assert __debug__ and not q.old
viewer=q.base.parent/("check"+q.base.name[1:])/"payload"/"app"
sys.path.insert(0,str(viewer))
import evidence068
assert Path(evidence068.__file__).resolve()==viewer/"evidence068.py"
assert Path(evidence068.compare610.__file__).resolve()==viewer/"compare610.py"
assert evidence068.compare610.VERSION==q.VERSION

def measured(route, speed, fault):
    c=q.mock.PerDispense()
    try:
        c.setUp()
        step=q.recipes.infusion() if route==1 else q.recipes.wash()
        step['flowUlMin']=speed*60
        points=[]
        frames=c.t.rig.frames
        # Since V0.8.2 a paired FC03 must have its complete minimum wire
        # budget *before* sending. Keep the original V0.7.14 half-ms pre-send
        # case as a refusal. For the 749.5 ms completion case assign 50 ms to
        # the final response, not to an earlier position response. The full
        # group elapsed time and all production watchdogs stay unchanged.
        original=c.t.rig.filter
        pending=set()
        def reply(port,reg,tx,rx):
            answer=original(port,reg,tx,rx)
            n=len(points)
            if n in pending and (port,reg)==(('COM4',7) if n==30 else ('COM5',1)):
                pending.remove(n)
                c.t.t+=.050
                points[-1]=(c.t.t,len(frames))
            return answer
        c.t.rig.filter=reply
        def clocks(stroke,n):
            assert stroke==1 and c.stops==[1] and n<=36
            if n==1:
                lag=0.
            elif n<=23:
                lag=.140  # with 80 ms interval = 220 ms between probes
            elif n==24:
                lag=.079
            else:
                lag=(.7495-.120)/3.
                if n==fault and fault!=27:
                    lag+=.002
                if n in (27,30,33,36) and fault!=27:
                    lag-=.050
                    pending.add(n)
            c.t.t+=lag
            c.t.pump[3]=26844 if n<24 or n==30 else 0
            points.append((c.t.t,len(frames)))
        c.inject=clocks
        result=c.play([2],[step],terminal="fault" if fault else "completed",blocked=1 if fault else None)
        assert c.stops==[1] and c.t.commands[-1]==q.STOP
        assert len(points)==(fault or 36)
        elapsed=lambda n:points[n-1][0]-points[0][0]
        assert abs(elapsed(24)-4.999)<1e-5
        if fault==27:
            assert abs(elapsed(27)-5.7485)<1e-5 and result['recoveryRequired'] and not c.events
            assert result['postStopReview']['errorClass']=='ReadBudgetError'
            assert not any(x[1][1]!=3 for x in frames[points[0][1]:])
            return result['state']
        assert abs(elapsed(30)-(6.498+.002*(fault==30)))<1e-5
        if fault:
            assert result['recoveryRequired'] and not c.events
            assert ("lateRetry" in (result.get("p1Monitoring") or result.get("portMonitoring") or {}))==(fault!=30)
            assert not any(x[1][1]!=3 for x in frames[points[0][1]:])
        else:
            assert abs(elapsed(36)-7.997)<1e-5
            assert not result['recoveryRequired'] and len(c.events)==1
            info=c.events[0]['evidence']['p1Monitoring' if route==1 else 'portMonitoring']
            for reading, millis in [(info['verification']['waitMs'],4999),(info['verification']['elapsedMs'],1499),
                                    (info['lateRetry']['initialMs'],1499),(info['lateRetry']['triggerMs'],6498)]:
                assert abs(reading-millis)<=1
            assert info['lateRetry']['count']==1 and info['lateRetry']['round']==6
            report=evidence068.analyze(c.archive)
            assert report['autoP1Monitoring' if route==1 else 'autoPortMonitoring'][0]['lateRetry']==info['lateRetry']
        return result['state']
    finally:
        c.doCleanups()

for case in (27,0,30,33,36):
    rows=Counter(measured(route,speed,case) for route in (1,8) for speed in (1,2))
    assert rows=={'fault' if case else 'completed':4}
    print("PASS",("insufficient 0.5 ms before next query","all groups under 750 ms","late first verification","late retry group one","late retry group two")[(27,0,30,33,36).index(case)],dict(rows))
print("Simulated replies: first zero 4999 ms, recurrence 6498 ms, final zero 7997 ms.")
print("Four successful cases, twelve injected deadline failures and four pre-send refusals. One STOP, no further write. No hardware.")
