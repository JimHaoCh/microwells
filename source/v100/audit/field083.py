"""Check the December 22 export, sanitized frame table, budget, and recovery. Offline."""
from pathlib import Path
from datetime import datetime
import sys, argparse, json, unittest

def project(d):
    from modbus import crc16, decode_response, minimum_read_seconds
    import wire063
    s=d["summary"]
    assert d["appVersion"]=="0.8.2" and s==d["events"][-1]["summary"]
    assert d["archiveState"]=="incomplete" and s["state"]=="fault"
    assert s["faultDevice"]=="valve" and s["phase"]=="delivery" and s["strokeIndex"]==2
    assert s["formalVolumeUl"]==49 and s["chipRinseVolumeUl"]==0
    assert s["valvePort"]==s["interruptedPort"]==1
    assert s["pumpMotion"]==s["pumpPositionUl"]==s["pumpTargetUl"]==0
    assert s["stopAttempted"] and s["stopAcknowledged"] and s["postStopReadback"]["samples"]==2
    assert s["postStopReadback"]["reportedStopped"] and "positionAnomaly" not in s
    scan=wire063.checked(s["wireTrace"])
    assert len(scan)==128 and scan[-1]["seq"]==1593 and [x["seq"] for x in scan if x["result"]!="ok"]==[1581]
    missing,withheld=[x for x in s["transactionTrace"] if x.get("errorClass")]
    assert (missing["port"],missing["register"],missing["count"],missing["rxBytes"])==("COM4",7,2,0)
    assert (withheld["port"],withheld["register"],withheld["count"],withheld["txBytes"])==("COM5",1,2,0)
    assert withheld["timeoutMs"]<minimum_read_seconds(9600,2)*1000
    assert withheld["errorClass"]=="ReadBudgetError" and missing["errorClass"]=="NoResponse"
    kinds=[x["kind"] for x in d["recoveryEvents"]]
    assert kinds==["recovery_verified"]
    detail=dict(probeMs=missing["timeoutMs"],remainingMs=withheld["timeoutMs"],stopAck=True,reviewPort=1)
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


if __name__=="__main__":
    root=Path(__file__).resolve().parents[1]
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--extracted-payload",type=Path)
    p.add_argument("export",type=Path,nargs="?")
    args=p.parse_args()
    if not __debug__: p.error("Run without -O")
    base=(args.extracted_payload or root/"payload").resolve()
    sys.path[:0]=[str(base/"app"),str(base/"vendor"),str(root/"tests")]
    import desktop,test_field083 as checks
    assert desktop.VERSION=="1.0.0" and Path(desktop.__file__).resolve()==base/"app/desktop/__init__.py"
    if args.export:
        assert project(json.loads(args.export.read_bytes()))==checks.fixture()
        print("V0.8.2 original matched, 128 frames and observed timing. COM5 request withheld at 29.432 ms. STOP ACK.",flush=True)
    print("The missing valve reply and any subsequent run are simulated. No port opened.",flush=True)
    unittest.main(module=checks,argv=["field083"],verbosity=2)
