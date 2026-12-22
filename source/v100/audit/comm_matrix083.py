"""Exercise V1.0.0 original-port discharge reviews on in-memory RTU, no hardware.
From source/: python -B v100/audit/comm_matrix083.py v100 check100
Also accepts extracted Flow and Check payload roots in place of v100/check100.
"""
import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from itertools import product
from collections import Counter
import ports714 as roles
from test_comm083 import Scenario, STOP, DISPENSE
from test_settled067 import wash

if not __debug__ or len(sys.argv)!=3: raise RuntimeError("Supply Flow and Check roots, no -O")
sys.path.append(str(Path(sys.argv[2]).resolve()/'payload/app'))
import evidence068
assert roles.q.VERSION==evidence068.compare610.VERSION=='1.0.0'
assert Path(evidence068.__file__).resolve()==Path(sys.argv[2]).resolve()/'payload/app/evidence068.py'

RECEIPTS={'ack':'acknowledged','prevented':'prevented','noecho':'sent_no_echo'}
RECOVERABLE={'missing':'NoResponse','delay':'LateRead','outlier':'PositionExcursion'}
BLOCKED=('alarm','pump_alarm','valve','position','goal','motion','speed','halt','storage','port_gone','marker')
PROOF=[(p,roles.q.modbus.read_request(128,reg,n)) for p,reg,n in (
    ('COM5',27,5),('COM5',29,1),('COM5',1,2),('COM4',27,5),
    ('COM4',29,1),('COM4',3,2),('COM4',7,2))]*6

def run(c,n=1):
    # Post-failure diagnostics may repeat FC03 identity checks. Count actual
    # STOP entries separately, even when an identity failure prevents FC06.
    attempts=[]
    marks=[]
    stop=roles.q.executor.SerialDriver.stop
    event=c.t.runner.event
    def counted(d):
        attempts.append(len(c.t.rig.frames))
        return stop(d)
    def logged(*args,**kw):
        if kw.get('kind')=='automatic_comm_review':
            marks.append(len(c.t.rig.frames))
        return event(*args,**kw)
    with patch.object(roles.q.executor.SerialDriver,'stop',counted), patch.object(c.t.runner,'event',logged):
        if n==1:
            s=c.run()
        else:
            t=c.t
            t.runner.start(t.project,t.acks,x1_check=t.check)
            t.runner.thread.join(90)
            assert not t.runner.thread.is_alive()
            s=t.runner.snapshot()
    assert len(attempts)==n,(attempts,s.get('error'))
    assert len(marks)==s.get('autoCommResumeCount',0)
    for start,end in zip(attempts,marks):
        # No partial credit from rounds before a reset. At the point of
        # review the last 42 wire requests must be six fresh ordered sets.
        assert end-start>=42 and c.t.rig.frames[end-42:end]==PROOF
    return s

def verified(c,s,branch,context,*,n=1,resets=()):
    assert s['state']=='completed' and s.get('autoCommResumeCount')==n,(context,s.get('error'),s.get('lastCommFailure'))
    assert not c.t.runner.record.marker.exists() and c.t.commands.count(STOP)==n*int(branch!='prevented')
    assert ('COM4',4,65535) not in c.t.commands
    arc=c.t.runner.archive(s['runId'])
    report=evidence068.analyze(arc)
    assert report.get('autoCommResumeCount')==n,(context,report.get('notes'))
    events=[ev for ev in arc['events'] if ev.get('kind')=='automatic_comm_review']
    assert len(events)==len(report['commResumes'])==n
    for ev,receipt in zip(events,report['commResumes']):
        data=ev['evidence']
        assert receipt['zeroChecks']==len(data['rounds'])==6
        assert ev['volumeConfirmed'] is receipt['volumeConfirmed'] is False
        assert data['stopAcknowledged'] is (branch=='ack')
        assert data['stopWritePrevented'] is (branch=='prevented')
        for row in (data,receipt):
            assert row['stopDisposition']==RECEIPTS[branch] and row['stopWriteAttempts']==int(branch!='prevented')
            assert row['reviewResetCount']==len(resets) and 0<=row['reviewElapsedMs']<=5000
            assert [(x['errorClass'],x['discarded']) for x in row['reviewResets']]==list(resets),context

def held(c,s,branch,context):
    assert s['state']!='completed' and 'autoCommResumeCount' not in s and c.t.runner.record.marker.exists(),context
    assert c.t.commands.count(STOP)==int(branch!='prevented') and c.t.commands.count(DISPENSE)==1,context
    assert ('COM5',2,7) not in c.t.commands and ('COM4',4,65535) not in c.t.commands,context
    assert not evidence068.analyze(c.t.runner.archive(s['runId'])).get('autoCommResumeCount'),context

counts=Counter()
for (dest,phase),speed,branch in product(roles.ALL,(1,2),RECEIPTS):
    test=TestCase()
    try:
        c=Scenario(test,branch)
        planned,later=roles.set_protocol(c.t,dest,phase,speed)
        s=run(c)
        context=(dest,phase,speed,branch)
        verified(c,s,branch,context)
        assert c.t.commands==(planned[:-1] if branch=='prevented' else planned)+later,(context,c.t.commands)
        assert s['lastCompletedStepId']=='after'
        assert s['lastCommReview']['portId']==dest and s['lastCommReview']['phase']==phase
        assert len(c.probes)==42 and c.sid==1
        counts[phase]+=1
    finally:test.doCleanups()
print("PASS",sum(counts.values()),dict(counts),"60/120 uL/min, STOP acknowledged, prevented and sent without echo. Check matched.",flush=True)

resumed=blocked=0
for branch,trip,fault in product(RECEIPTS,range(1,7),(*RECOVERABLE,*BLOCKED)):
    test=TestCase()
    try:
        c=Scenario(test,branch,trip=trip)
        respond=c.respond
        def inject(p,reg,tx,a):
            if c.proving:c.branch=fault
            return respond(p,reg,tx,a)
        c.t.rig.filter=inject
        s=run(c)
        context=(branch,trip,fault)
        if fault in RECOVERABLE:
            verified(c,s,branch,context,resets=[(RECOVERABLE[fault],trip-1)])
            assert c.t.commands.count(DISPENSE)==2 and c.sid==1,context
            resumed+=1
        else:
            assert c.proof>=trip and len(s['lastCommFailure']['rounds'])==trip-1,(context,c.proof)
            held(c,s,branch,context)
            blocked+=1
    finally:test.doCleanups()
print("PASS",resumed,"isolated missing, late and 26844 replies across rounds 1-6. Six fresh rounds and Check matched.",flush=True)
print("PASS",blocked,"blocking faults across rounds 1-6 and all STOP dispositions. No replay, HOME, or next step.",flush=True)

for branch,drops in product(RECEIPTS,((3,8),(3,8,14),None)):
    test=TestCase()
    try:
        c=Scenario(test,branch)
        t=c.t
        respond=c.respond
        trips=[]
        def repeated(p,reg,tx,a):
            reply=respond(p,reg,tx,a)
            if ((p,tx)==PROOF[0] and (trips or c.proving)
                    and not t.runner.status.get('autoCommResumeCount') and 'lastCommFailure' not in t.runner.status):
                trips.append(t.t)
                if drops is None:
                    t.t+=.16
                    return b''
                if len(trips) in drops:return b''
            return reply
        t.rig.filter=repeated
        s=run(c)
        context=(branch,drops,len(trips))
        if drops:
            resets=[('NoResponse',j-i-1) for i,j in zip((0,*drops),drops)]
            verified(c,s,branch,context,resets=resets)
            assert len(trips)==drops[-1]+6 and t.commands.count(DISPENSE)==2 and c.sid==1,context
        else:
            held(c,s,branch,context)
            failure=s['lastCommFailure']
            assert not failure['rounds'] and 2<=failure['reviewResetCount']<=len(trips)<64,context
            assert 4<trips[-1]-trips[0]<5,context
    finally:test.doCleanups()
print("PASS 6 repeated gaps (2 and 3 drops), 3 persistent gaps held within the review deadline. Check matched.",flush=True)

for branch in RECEIPTS:
    test=TestCase()
    try:
        def repeats(t):
            t.project['steps']=[wash(40,cycles=10)|dict(id='s'+str(i)) for i in range(10)]
        c=Scenario(test,branch,per_stroke=True,setup=repeats)
        s=run(c,100)
        verified(c,s,branch,branch,n=100)
        assert c.sid==100 and c.t.commands.count(DISPENSE)==100
        assert len(c.probes)==4200 and s['dispenseDiagnostics']['saved']==100
        print('PASS',branch,'100 successive exceptions on P8, 100 discharges, 600 complete fresh rounds. Check matched all 100.',flush=True)
    finally:test.doCleanups()
