"""Reproduce the late round-six dropout and independent confirmation budget.

From source/ with both source trees available:
    python -B v100/audit/clock085.py v100 --check check100
    python -B v100/audit/clock085.py v084
Can also target extracted payloads. Optionally pass --archive FILE for the
original V0.8.3 P1 incident. Only the wire timing of the last 16 groups is
reused with synthetic healthy replies. No serial or USB interaction.
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import unittest

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('flow',type=Path)
p.add_argument('--check',type=Path)
p.add_argument('--archive',type=Path)
a=p.parse_args()
if not __debug__:
    raise SystemExit('Assertions must be enabled')
base=Path(__file__).resolve().parents[1]
payload=a.flow.resolve()/'payload'
sys.path[:0]=[str(payload/'app'),str(payload/'vendor'),str(base/'tests')]
from desktop import VERSION
from test_time085 import GROUP, Time085, scenario
import comm083
import modbus

assert Path(comm083.__file__).resolve()==payload/'app/comm083.py'
assert VERSION in ('0.8.4','0.8.5','1.0.0')
modern=VERSION in ('0.8.5','1.0.0')
if a.check:
    import importlib
    sys.path.append(str(a.check.resolve()/'payload/app'))
    evidence=importlib.import_module('evidence068')
    assert Path(evidence.__file__).resolve()==a.check.resolve()/'payload/app/evidence068.py'

def evaluate(case,expected,**kw):
    test=Time085()
    try:
        c=scenario(test,**kw)
        if expected:
            proof=test.success(c)
            last=proof['reviewElapsedMs']
            first=proof['firstRoundMs']
        else:
            test.blocked(c)
            first=last=None
        if a.check:
            report=evidence.analyze(c.t.runner.archive(c.status['runId']))
            assert bool(report.get('autoCommResumeCount'))==expected,(report.get('notes'),case)
            if expected:
                review,=report['commResumes']
                assert review['zeroChecks']==6 and review['firstRoundMs']==first
                assert review['reviewElapsedMs']==last
        return dict(times=c.read_at,first=first,six=last,state=c.status['state'],
                    kept=len(c.status.get('lastCommFailure',{}).get('rounds',[])))
    finally:
        test.doCleanups()

print('Testing V'+VERSION+' with in-memory equipment and virtual time.')
for branch in ('ack','prevented','noecho'):
    data=evaluate(branch,modern,branch=branch,drops=(5,10,16))
    assert 4<data['times'][15]<5
    if branch=='noecho':
        assert abs(data['times'][15]-4.1928)<.0001
        assert abs(data['times'][16]-4.4586)<.0001
        if modern:
            assert abs(data['six']-5787.6)<.002
        else:
            assert data['kept']==3
    print('PASS',branch,'sixth round lost at %.1f ms, first new response group %.1f ms'%(
          1000*data['times'][15],1000*data['times'][16]), data['state'],
          'sixth group ms' if modern else 'final group count',
          data['six'] if modern else data['kept'])
    evaluate(branch+' expiry',modern,branch=branch,drops=(5,10,16),deadline=.04)
print('PASS original motion budget with only 40 ms remaining, all STOP dispositions.')
if modern:
    for name,want,args in (
        ('admission deadline expired',False,dict(deadline=0.)),
        ('first at 4999 ms',True,dict(lag=4.719,onset_ms=280.)),
        ('first after 5000 ms',False,dict(lag=4.721,onset_ms=280.)),
        ('remaining five 1499 ms',True,dict(lag=4.1,next_ms=239.8)),
        ('remaining five 1501 ms',False,dict(lag=4.1,next_ms=240.2)),
        ('no extra retry after 5 s',False,dict(lag=4.1,drops=(6,))),
        ('wrong port after 5 s',False,dict(lag=4.1,conflict='wrong')),
        ('alarm after 5 s',False,dict(lag=4.1,conflict='alarm')),
        ('motion after 5 s',False,dict(lag=4.1,conflict='motion')),
        ('cancel after 5 s',False,dict(lag=4.1,conflict='cancel')),
        ('stale state at commit',False,dict(lag=4.1,after_six=.51)),
        ('commit after 6500 ms',False,dict(lag=4.719,onset_ms=280.,after_six=.2))):
        result=evaluate(name,want,**args)
        print('PASS',name,result['state'])

if a.archive:
    doc=json.loads(a.archive.read_text(encoding='utf-8-sig'))
    trace=doc['summary']['wireTrace']
    assert doc['appVersion']=='0.8.3' and len(trace)==128
    groups=[]
    for n in range(16):
        chunk=trace[16+n*7:23+n*7]
        ticks=[]
        prev=None
        for k,(frame,(port,query)) in enumerate(zip(chunk,GROUP,strict=True)):
            assert frame['seq']==7444+7*n+k and frame['result']=='ok'
            assert frame['port']==port and bytes.fromhex(frame['txHex'])==query
            rx=bytes.fromhex(frame['rxHex'])
            assert modbus.crc16(rx)==modbus.crc16(query)==0
            if k==5:
                assert modbus.decode_response(query,rx)==[26844,0]
            out=datetime.fromisoformat(frame['txAt'])
            end=datetime.fromisoformat(frame['endAt'])
            assert out<end and (not prev or out>prev)
            ticks.append(round((end-(prev or out)).total_seconds()*1e6))
            prev=end
        groups.append(ticks)
    spans=[]
    for i in range(11):
        times=sum(groups[i:i+6],[])
        spans.append((sum(times)+300000)/1000)
        data=evaluate(i,modern,lag=4.5,timed_us=times)
        if modern:
            assert abs(data['six']-(4500+spans[-1]))<.002
    print('PASS all 11 six-group timing windows %.3f to %.3f ms with synthetic replies.'%(
          min(spans),max(spans)))
    print('The original log did not recover spontaneously. It was not a late timeout.')
if a.check:
    print('PASS independent Check receipt validation matched every simulated result.')
