"""Exercise a long run, offline only. All serial ports are test doubles."""
from pathlib import Path
import sys
if not __debug__:
    raise RuntimeError("Assertions must be enabled.")
root=Path(__file__).resolve().parents[1]
target=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else root
sys.path[:0]=[str(target/'payload/app'),str(target/'payload/vendor'),str(root/'tests')]
import test_home079 as harness
import executor, desktop
assert desktop.VERSION == "1.0.0"
assert Path(executor.__file__).resolve()==target/'payload/app/executor.py'
import test_endpoint0710 as cases
sys.path.insert(0,str(target.parent/'check100/payload/app'))
import evidence068
assert Path(evidence068.__file__).resolve()==target.parent/'check100/payload/app/evidence068.py'
assert Path(evidence068.compare610.__file__).resolve()==target.parent/'check100/payload/app/compare610.py'
assert evidence068.compare610.VERSION==desktop.VERSION
base=cases.Endpoint710()
try:
    samples=[i%3 for i in range(100)]+[0]
    fixture=base.rig(samples)
    t=fixture.t
    n=100
    # Delay injected into each synthetic read, different from wall time.
    # Make all 100 opted-in waste strokes enter the final assessment, then
    # inject the same outlier on check six. The subsequent P1 injection
    # must use the original route and must not reuse the HOME privilege.
    post=[]
    def pre(i):
        t.t+=.045
        if fixture.case.number==101:
            t.pump[3]=26844 if i in (1,2,6) else 0
        else:
            t.pump[3]=26844 if (i+fixture.case.number)%2==0 else 0
    def sent():
        post.append(0)
    def after():
        if fixture.case.active or not post or post[-1]>=14:
            return
        post[-1]+=1
        t.pump[3] = 26844 if post[-1]==7 else 0
    fixture.pre, fixture.on_send, fixture.after=pre,sent,after
    fixture.case.script=[2,1]*(n//2)+[2]
    t.project['steps']=[harness.plan.wash(100,n),harness.plan.infusion()]
    t.runner.start(t.project,t.acks,x1_check=t.check)
    t.runner.thread.join(90)
    s=t.runner.snapshot()
    assert not t.runner.thread.is_alive()
    assert s['state']=='completed',(s['state'],s['error'])
    assert s['autoP8HomeCount']==n and not s['autoP8HomeUnconfirmed']
    assert s['zeroReviewCounts']==dict(level1=0,level2=n+1)
    assert fixture.seen==list(range(1,n+1)) and fixture.case.stops==list(range(1,n+2))
    assert not fixture.service_path.exists() and not t.runner.record.marker.exists()
    assert [v for p,r,v in t.commands if p=='COM4' and r==4]==[100,0,65535]*n+[120,0]
    assert [v for p,r,v in t.commands if p=='COM5' and r==2]==[7,8]*n+[2,1]
    assert s['formalVolumeUl']==100
    doc=t.runner.archive(s['runId'])
    assert doc['summary']['state']=='completed' and doc['summary']['autoP8HomeCount']==n
    for kind in ('automatic_p8_assessment','automatic_p8_home_intent','automatic_p8_home','automatic_zero_review'):
        items=[e for e in doc['events'] if e.get('kind')==kind]
        assert [e['strokeIndex'] for e in items]==list(range(2,n*2+1+2*(kind=="automatic_zero_review"),2))
        assert all(e['volumeConfirmed'] is False for e in items)
    assert len(list(t.root.glob('recovery051-*.reviewed.json')))==n
    assert post==[14]*n,post
    summary=evidence068._combined_review(doc)
    assert len(summary["p1"])==1
    p1=summary["p1"][0]
    assert dict(strokeIndex=202,windowMs=5000,resets=3,observations=3,zeroChecks=6,verificationMs=1500).items() <= p1.items(), p1
    assert p1["verification"]["phase"]=="original" and p1["verification"]["waitMs"]<5000 and p1["verification"]["elapsedMs"]<1500
    assert len(summary['monitoring'])==n
    for item in summary['monitoring']:
        assert item['finalAssessment']['relapses']>=2 and 5000<=item['finalAssessment']['elapsedBeforeMs']<5500
        assert item['postHome']==dict(resets=1,observations=2)
    assert summary['count']==100 and summary['strokes']==list(range(2,201,2))
    assert [ep['positionUl'] for ep in summary['endpoints']]==samples[:-1]
    assert all(ep['zeroChecks']==6 for ep in summary['endpoints'])
    print("PASS Check matched all 100 endpoint receipts (0,1,2 repeated) including 600 independent zero checks.")
    print("In-memory fault injection with virtual time. Not a physical endurance or thermal test.")
    print("PASS 100 successive P8 waste strokes with five seconds of alternating zeros and outliers, plus a relapse on check six after HOME. First-hit motion alternates 1/0.")
    print("PASS exactly one STOP and one acknowledged optical return per P8 incident. All 100 audit sets matched.")
    print("PASS one P1 infusion with repeated outliers, six new checks and no HOME, extra doses or valve writes. No pending markers.")
    print("Total RTU exchanges",len(t.rig.frames),"writes",len(t.commands),"final state",s['state'])
finally:
    base.doCleanups()
