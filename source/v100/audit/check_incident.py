"""Audit a copy of the 2026-12-17 RC4 incident. Usage: python -B audit/check_incident.py run.json trace.txt"""
from pathlib import Path
from copy import deepcopy
from unittest.mock import patch
from tempfile import TemporaryDirectory
import json, sys
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'payload/app'))
import executor, modbus, hardware
from desktop import model, VERSION
if not __debug__:
    raise SystemExit("Run without -O")
src,trace=map(Path,sys.argv[1:])
j=json.loads(src.read_text("utf-8-sig"))
p=j["projectSnapshot"]
initial=deepcopy(p)
assert model.parse(model.serialize(p))==p
assert model.unsupported_rate_steps(p)==(1,3)
assert [s["flowUlMin"] for s in p["steps"]]==[10,120,10]
s=j['summary']
assert (s["faultDevice"],s["phase"],s["valvePort"],s["pumpPositionUl"])==('pump','pulse_on',1,114)
assert s["stopAcknowledged"] and not s["physicalStopConfirmed"]
assert sum(e.get("kind")=="motion_intent" and e.get("phase")=="pulse_on" for e in j["events"])==6
assert sum(e.get("message")=="Pulse cycle completed" for e in j["events"])==5
with TemporaryDirectory() as temp, patch.object(modbus,'_serial_factory',side_effect=AssertionError('port access')) as serial, patch.object(hardware,'enumerate_ports',side_effect=AssertionError('scan')) as scan:
    runner=executor.Runner(storage=Path(temp),app_version=VERSION)
    try:
        runner.start(p,j["acknowledgements"])
    except ValueError as ex:
        assert '60' in str(ex) and '120' in str(ex),str(ex)
    else:
        raise AssertionError('Old rates were accepted')
    scan.assert_not_called()
    serial.assert_not_called()
    assert p==initial and not runner.record.marker.exists()
lines=trace.read_text("utf-8-sig").splitlines()
samples=[]
last={}
for line in lines:
    if not line.startswith('2026-12-17T22:07:') or ' RX  ' not in line and ' TX  ' not in line:
        continue
    stamp,port,side,hexdata=line.split(maxsplit=3)
    frame=bytes.fromhex(hexdata)
    assert modbus.crc16(frame)==0 and frame[1]==3
    if side=='TX':
        last[port]=frame
    else:
        req=last.pop(port)
        assert frame[:2]==req[:2] and frame[2]==2*int.from_bytes(req[4:6],'big')==len(frame)-5
        samples.append((port,int.from_bytes(req[2:4],'big'),frame[3:-2].hex()))
assert not last and samples[-3:]==[('COM5',1,'00010001'),('COM4',3,'00710072'),('COM4',7,'00010000')]
assert samples.count(('COM4',3,'00710072'))==8
# Use a temporary copy of the submitted snapshot & historical events with
# two explicit in-memory adapters. No physical enumeration or serial handles.
sys.path.insert(0,str(root/'tests'))
from test_recovery051 import ServiceRig, HOME, ALIGN, EMPTY
from test_manual034 import NoDelayEvent
from run_record import RunRecord
from desktop import rc_recover, recovery051, waste052
import time
from types import SimpleNamespace
P8=("COM5",modbus.write_request(128,2,8))
PUMP={"align":ALIGN,"empty":EMPTY,"home":HOME}
assert p["ports"][7]["id"]==8 and p["ports"][7]["role"]=="waste"
def scenario(actions):
    rig=ServiceRig()
    cfg=deepcopy(p["hardware"])
    rig.ports=deepcopy(list(cfg["usbPairing"].values()))
    for port,reg,raw in samples[-3:]:
        pair=bytes.fromhex(raw)
        rig.words[port].update({reg:int.from_bytes(pair[:2],"big"),reg+1:int.from_bytes(pair[2:],"big")})
    routed=actions[0] in ("p8_empty","p8_home")
    expected=[]
    with TemporaryDirectory() as temp, patch.object(hardware,'enumerate_ports',lambda:rig.ports), \
            patch.object(modbus,'_serial_factory',rig.open), \
            patch.object(modbus,'time',SimpleNamespace(monotonic=time.monotonic,sleep=lambda _:None)):
        directory=Path(temp)/"MicrowellFlow"
        record=RunRecord(directory)
        record.acquire()
        try:
            record.prepare({k:v for k,v in j.items() if k not in ("summary","archiveState","events")})
            record.begin(j["runId"])
            for event in j["events"]:
                record.append(event)
        finally:
            record.release()
        for action in actions:
            # Start a new controller instance before each read-only closure too.
            inst=executor.Runner(storage=directory,app_version=VERSION)
            assert inst.snapshot()["recoveryRequired"]
            args=(cfg,"isolated",directory,inst,NoDelayEvent(),"zh")
            current=rc_recover.inspect(*args)
            assert rig.writes==expected, "Restart and inspection must not trigger motion"
            if action in ("p8_empty","p8_home"):
                assert (current.port,current.position,current.target)==(1,113,114)
                assert action in waste052.choices(p,"isolated",directory,current)
                waste052.perform(*args,current,project=p,action=action,confirmed=True,
                                 pressure_clear=True,waste_clear=True,allow_x1=current.x1,
                                 primed=True,zero_known=action=="p8_empty")
                expected.append(P8)
                assert rig.writes==[P8]
                assert record.marker.exists() and inst.snapshot()["recoveryRequired"]
                continue
            if routed:
                assert current.port==8
                if action!="resolve":
                    assert (current.position,current.target)==(113,114)
                    assert waste052.stage(directory,current)==action
                else:
                    assert (current.position,current.target)==(0,0)
            assert action in recovery051.options(cfg,"isolated",directory,current)
            recovery051.perform(*args,current,action=action,confirmed=True,allow_x1=current.x1,
                            project=p,waste_port=current.port,primed=True,zero_known=action!="home",
                            home_understood=action=="home")
            if action!="resolve":
                expected.append(("COM4",PUMP[action]))
                assert record.marker.exists() and inst.snapshot()["recoveryRequired"]
            assert rig.writes==expected, "No unrequested movement or resume"
            assert recovery051.pending(directory)==(action!="resolve")
        assert not inst.snapshot()["recoveryRequired"]
        archive=inst.archive(j["runId"])
        assert archive["archiveState"]=="incomplete"
        assert archive["projectSnapshot"]==initial==p and archive["events"]==j["events"]
        assert not record.marker.exists() and all(w.closed for w in rig.wires)
        if routed:
            assert rig.writes==[P8,("COM4",EMPTY if actions[0]=="p8_empty" else HOME)]
        else:
            assert rig.writes==[("COM4",f) for f in ([HOME] if actions[0]=="home" else [ALIGN,EMPTY])]
        final_port=8 if routed else 1
        assert rig.words["COM5"][1]==rig.words["COM5"][2]==final_port
        assert rig.words["COM4"][3]==rig.words["COM4"][4]==0
        return dict(actions=actions,physicalAccess=False,valveWrites=rig.writes.count(P8),
                    pumpWrites=sum(port=="COM4" for port,_ in rig.writes),finalValvePort=final_port,
                    finalPositionUl=rig.words["COM4"][3],finalTargetUl=rig.words["COM4"][4],
                    interruptedArchivePreserved=True)
cases=[scenario(["align","resolve","empty","resolve"]),scenario(["home","resolve"]),
       scenario(["p8_empty","empty","resolve"]),scenario(["p8_home","home","resolve"])]
print(json.dumps(dict(application=VERSION,transport='in-memory',recoveryCases=cases,snapshotRoundtrip=True,blockedSteps=[1,3],portAccesses=0,oldRun=dict(completedPulses=5,attemptedPulses=6,phase=s['phase'],fault=s['error'],recordedPositionUl=114,stopAcknowledged=True,physicalStopConfirmed=False),laterTrace=dict(matchedReadReplies=len(samples),validCRC=True,consistentPositionPairs=8,port=1,positionUl=113,targetUl=114,motion=0)),indent=2))
