"""Compare both original field exports against the anonymous 128-frame fixtures.
python -B audit/field082.py [--extracted-payload path/to/payload] [first.json second.json]
Only the retained tails, recipe parameters and logged outcomes are known.
"""
from datetime import datetime
import argparse
import json
from pathlib import Path
import sys
import unittest

def project(d):
    from modbus import crc16,decode_response
    import wire063
    s,v=d['summary'],d['appVersion']
    assert v in ('0.8.0','0.8.1') and d['archiveState']=='incomplete'
    assert d['mode']=='hardware-position-derived' and s==d['events'][-1]['summary']
    assert d['deviceIdentities']==dict(pump=[128,4,512,256,0],valve=[128,4,1,256,0])
    assert s['state']=='fault' and s['valvePort']==s['interruptedPort']==1
    assert s['requestedTargetUl']==s['pumpPositionUl']==s['pumpTargetUl']==0
    assert s['pumpMotion']==1 and s['stopAttempted'] is True
    e=d['recoveryEvents']
    assert all(x['runId']==d['runId'] and x['time']>s['endedAt'] for x in e)
    assert e[-1]['operatorConfirmed'] is True and e[-1]['pumpPositionUl']==0
    kinds=[x['kind'] for x in e]
    scan=wire063.checked(s['wireTrace'])
    assert len(scan)==128
    if v=='0.8.0':
        assert s['phase']=='delivery' and s['scheduleOutcome']=='ended_unverified'
        assert s['positionAnomaly']['raw']==s['postStopReview']['last']['raw']==26844
        assert s['positionAnomaly']['movingAtTargetSamples']==6
        assert s['stopAcknowledged'] is True and s['postStopReadback']['reportedStopped'] is True
        assert s['p1Monitoring']['observations']==16 and s['strokeIndex']==6
        assert d['acknowledgements']['autoP8Home'] is True and e[-1]['valvePort']==8
        assert kinds==['p8_selection_intent','p8_selection_verified','service_intent','service_readback',
                       'service_operator_review','recovery_verified']
        intent,home=e[2:4]
        assert intent['operatorConfirmed'] is True and intent['serviceId']==home['serviceId']
        assert home['action']=='home' and home['valvePort']==8 and home['acknowledged'] is True
        assert all(home['lastSample'][k]==0 for k in ('positionUl','targetUl','motion'))
        assert [x['result'] for x in scan]==['ok']*128
        detail=dict(lastGapUs=round((datetime.fromisoformat(s['endedAt'])-datetime.fromisoformat(scan[-1]['endAt'])).total_seconds()*1e6),movingZeroes=6,stopAck=True,reviewPort=8,manualHome=True)
    else:
        assert s['phase']=='chip_rinse' and 'positionAnomaly' not in s and s['strokeIndex']==4
        assert s['stopAcknowledged'] is False and s['stopWritePrevented'] is True
        assert 'postStopReadback' not in s and kinds==['recovery_verified'] and e[-1]['valvePort']==1
        tx=s['transactionTrace']
        missing=[x for x in tx if x.get('errorClass')=='NoResponse']
        assert [(x['register'],x['timeoutMs']) for x in missing]==[(27,200.0),(7,7.566)]
        assert [(i,x['result']) for i,x in enumerate(scan) if x['result']!='ok']==[
            (120,'NoResponse'),(126,'NoResponse'),(127,'ProtocolError')]
        assert scan[-1]['rxHex']=='00 CA FB'
        detail=dict(probeMs=200.0,remainingMs=7.566,stopAck=False,stopWritePrevented=True,reviewPort=1)
    assert [x['strokeIndex'] for x in d['events'] if x.get('kind')=='stroke_verified']==list(range(1,s['strokeIndex']))
    epoch=datetime.fromisoformat(scan[0]['txAt'])
    frames,rows=[],[]
    for x in scan:
        tx,rx=[bytes.fromhex(x[k]) for k in ('txHex','rxHex')]
        assert crc16(tx)==0
        if x['result']=='ok':
            assert crc16(rx)==0
            decode_response(tx,rx)
        row=[{'COM4':'P','COM5':'V'}[x['port']],tx.hex(),rx.hex()]
        if row not in frames:
            frames.append(row)
        a,b=[round((datetime.fromisoformat(x[k])-epoch).total_seconds()*1e6) for k in ('txAt','endAt')]
        assert a<b and (not rows or a>=rows[-1][1])
        rows.append([a,b,frames.index(row)])
    fields=('type','sourcePort','washPort','chipPort','wastePort','flowUlMin','aspirateFlowUlMin',
            'volumeUl','transitionUl','cycles','conditioningUl','conditioningCycles','durationSec')
    steps=[dict(id='step'+str(i),**{k:step[k] for k in fields if k in step})
           for i,step in enumerate(d['projectSnapshot']['steps'],1)]
    for step in steps:
        if step['type']=='wait':
            step['label']='Wait'
    return dict(steps=steps,frameTable=frames,tailUs=rows,outcome=detail,recovery=kinds)

def main():
    root=Path(__file__).resolve().parents[1]
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--extracted-payload',type=Path)
    p.add_argument('exports',nargs='*',type=Path)
    a=p.parse_args()
    if not __debug__ or len(a.exports) not in (0,2):
        p.error('Run without -O and supply both archives or neither.')
    base=(a.extracted_payload or root/'payload').resolve()
    sys.path[:0]=[str(base/'app'),str(base/'vendor'),str(root/'tests')]
    import desktop, test_field082 as checks
    from desktop import guidance077,timeout078
    assert desktop.VERSION=='1.0.0' and Path(desktop.__file__).resolve()==base/'app/desktop/__init__.py'
    found=set()
    for path in a.exports:
        d=json.loads(path.read_bytes())
        v=d['appVersion']
        assert v not in found and project(d)==checks.case(v)
        found.add(v)
        # Evaluate the original fault before the later service receipt.
        # Exports are never supplied to a live recovery routine.
        s=dict(d['summary'],recoveryRequired=True,mode=d['mode'],runId=d['runId'])
        assert guidance077.candidate(s)
        assert timeout078.incident(s)==(v=='0.8.1')
        print('Matched 128 original frames, relative timing, recovery events and fault routing',v,flush=True)
    print('In-memory tests. Recorded prefixes with explicit hypothetical new replies. No ports opened.',flush=True)
    unittest.main(module=checks,argv=['field082'],verbosity=2)

if __name__=='__main__':
    main()
