"""Compare V0.7.14 exports to the bundled, de-identified V0.8.0 test cases.

    python -B audit/field080.py <25uL-export.json> <120uL-export.json>
    python -B audit/field080.py --extracted-payload path/to/payload <25.json> <120.json>

Without the two private originals the bundled replay still runs. It uses
the complete 128-frame tails and simulated setup on memory-backed adapters.
No private source paths, personal data or absolute timestamps are exported.
"""
from datetime import datetime
import argparse
import hashlib
import json
from pathlib import Path
import sys
import unittest


def project_case(data):
    """Use only the recipe fields needed to reproduce these two field cases."""
    from modbus import crc16, decode_response
    from run_record import encoded
    import wire063
    if not __debug__:
        raise RuntimeError('Run without -O')
    assert data['format'] == 'microwell-run-archive' and data['appVersion'] == '0.7.14'
    assert data['mode'] == 'hardware-position-derived'
    snap, s, events = data['projectSnapshot'], data['summary'], data['events']
    assert s == events[-1]['summary']
    assert data['deviceIdentities'] == {'pump':[128,4,512,256,0], 'valve':[128,4,1,256,0]}
    assert data['acknowledgements']['autoP8Home'] is True
    assert s['strokeIndex'] == 6 and s['valvePort'] == 1 and s['phase'] == 'delivery'
    steps = snap['steps']
    dose = steps[-1]['volumeUl']
    assert dose in (5, 100)
    ok = dose == 5
    assert s['state'] == ('completed' if ok else 'fault')
    assert data['archiveState'] == ('complete' if ok else 'incomplete')
    assert s['formalVolumeUl'] == (10 if ok else 199) and s['displacedVolumeUl'] == 40
    assert s['stepId'] == steps[2]['id']
    assert s['lastCompletedStepId'] == steps[2 if ok else 1]['id']
    assert [e['strokeIndex'] for e in events if e.get('kind') == 'stroke_verified'] == list(range(1,7 if ok else 6))
    assert [e['stepId'] for e in events if e.get('kind') == 'step_completed'] == [e['id'] for e in steps[:3 if ok else 2]]
    if ok:
        src = {k:v for k,v in data.items() if k not in ('manifest','events','archiveState','summary','recoveryEvents')}
        assert data['manifest'] == dict(runId=data['runId'],eventCount=len(events),
            snapshotSHA256=hashlib.sha256(encoded(src)).hexdigest(),
            eventsSHA256=hashlib.sha256(b''.join(encoded(e) for e in events)).hexdigest())
        assert not data.get('recoveryEvents') and not s.get('stopAttempted')
    else:
        assert s['stopAcknowledged'] is True and s['physicalStopConfirmed'] is False
        assert s['postStopReadback']['reportedStopped'] is True
        assert s['postStopReview']['last'] == dict(raw=26844,targetRaw=0,speed=1,motion=0)
        assert s['positionAnomaly']['movingAtTargetSamples'] == 5
        assert s['p1Monitoring']['observations'] == 16
        assert s['zeroReview']['strokeIndex'] == 4 and s['zeroReview']['port'] == 8
        assert s['positionAnomaly']['strokeIndex'] == 6 and s['positionAnomaly']['port'] == 1
        assert s['pumpPositionUl'] == 0 and s['pumpMotion'] == 1
        assert s['lastPumpSampleAt'] < s['positionAnomaly']['time'] < s['stopRequestedAt']
        assert s['stopResultAt'] < s['postStopReadback']['time'] < s['endedAt']
        recovery = data['recoveryEvents']
        assert [e['kind'] for e in recovery] == ['p8_selection_intent','p8_selection_verified','service_intent','service_readback']
        for e in recovery:
            assert e['runId'] == data['runId'] and e['time'] > s['endedAt']
        intent, home = recovery[-2:]
        assert intent['fromRaw'] == 26844 and intent['serviceId'] == home['serviceId']
        assert home['action'] == 'home' and home['acknowledged'] is True and home['valvePort'] == 8
        assert home['samplesRead'] == home['verifiedSamples'] == home['matchingSamples'] == 2
        assert all(home['lastSample'][k]==0 for k in ['positionUl','targetUl','motion'])
    frame_table, relative = [], []
    trace = wire063.checked(s['wireTrace'])
    assert len(trace) == 128
    epoch = datetime.fromisoformat(trace[0]['txAt'])
    for f in trace:
        assert f['result'] == 'ok'
        channel = {'COM4':'P','COM5':'V'}[f['port']]
        tx, rx = [bytes.fromhex(f[k]) for k in ('txHex','rxHex')]
        assert not crc16(tx) and not crc16(rx)
        decode_response(tx, rx)
        pair = [channel, tx.hex(), rx.hex()]
        if pair not in frame_table:
            frame_table.append(pair)
        start, end = (round((datetime.fromisoformat(f[k])-epoch).total_seconds()*1e6) for k in ('txAt','endAt'))
        assert 0 <= start < end and (not relative or relative[-1][1] <= start)
        relative.append([start, end, frame_table.index(pair)])
    # Numeric recipe and remapped step IDs only. No workspace, USB pairing,
    # names, machine locations, local time, operator identifiers or notes.
    fields = ('type','sourcePort','washPort','chipPort','wastePort','flowUlMin','aspirateFlowUlMin',
              'volumeUl','transitionUl','cycles','conditioningUl','conditioningCycles')
    sanitized = [dict(id='step'+str(i), **{k:step[k] for k in fields if k in step}) for i,step in enumerate(steps,1)]
    return dict(steps=sanitized, frameTable=frame_table, tailUs=relative)


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--extracted-payload', type=Path)
    parser.add_argument('originals', type=Path, nargs='*')
    args = parser.parse_args()
    if len(args.originals) not in (0,2) or not __debug__:
        parser.error('Run without -O, optionally supplying both original exports')
    payload = (args.extracted_payload or root/'payload').resolve()
    sys.path[:0] = [str(payload/'app'), str(payload/'vendor'), str(root/'tests')]
    import desktop
    import test_field080 as replay
    import outcome080
    assert Path(desktop.__file__).resolve() == payload/'app/desktop/__init__.py'
    print('Microwell Flow', desktop.VERSION, 'extracted payload' if args.extracted_payload else 'source')
    seen = set()
    for f in args.originals:
        data = json.loads(f.read_text('utf-8-sig'))
        original = project_case(data)
        capacity = original['steps'][-1]['volumeUl'] + original['steps'][-1]['transitionUl']
        assert original == replay.load_case(capacity) and capacity not in seen
        seen.add(capacity)
        before = json.dumps(data)
        result = outcome080.classify(data['projectSnapshot'], data['summary'])
        assert result == ('completed' if capacity == 25 else 'ended_unverified')
        assert before == json.dumps(data)
        print('Original V0.7.14', capacity, 'uL, all 128 requests and replies matched, both CRCs valid, offline outcome', result)
    print('Simulated setup and full RTU tail replay on memory-only adapters. No physical equipment.', flush=True)
    unittest.main(module=replay, argv=['field080'], verbosity=2)


if __name__ == '__main__':
    main()
