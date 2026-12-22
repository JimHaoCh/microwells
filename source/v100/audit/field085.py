"""Audit one V0.8.3 P1 endpoint archive and V1.0.0 behavior separately.

From source/ run python -B v100/audit/field085.py v100 [--archive export.json].
A second extraction (for example qa100/unpacked/v100) may replace the final
v100 argument. With no private archive the synthetic tests remain runnable.
Nothing in the source archive is opened as a device, imported or executed.
Only the two validated, anonymous step definitions enter the mock runner.
"""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from unittest import TestCase
import argparse
import json
import sys


STEPS = [
    dict(id="injection", type="infuse", sourcePort=2, chipPort=1, volumeUl=250,
         transitionUl=0, flowUlMin=60, aspirateFlowUlMin=120, wastePort=8,
         conditioningUl=0, conditioningCycles=0),
    dict(id="rinse", type="chip_rinse", washPort=7, chipPort=1, volumeUl=250,
         cycles=1, aspirateFlowUlMin=120, flowUlMin=120),
]
PUMP = [128, 4, 512, 256, 0]
VALVE = [128, 4, 1, 256, 0]


def original(doc):
    """Verify the 128 consecutive exchanges, final fault and later manual recovery."""
    import modbus
    import wire063
    assert doc["format"] == "microwell-run-archive" and doc["appVersion"] == "0.8.3"
    assert doc["archiveState"] == "incomplete" and doc["mode"] == "hardware-position-derived"
    assert doc["deviceIdentities"] == dict(pump=PUMP, valve=VALVE)
    assert doc["acknowledgements"] == dict(routing=True, primed=True, pulsed=True, autoCommResume=True)
    steps = doc["projectSnapshot"]["steps"]
    assert len(steps) == 2 and steps[0]["id"] != steps[1]["id"]
    clean = [{**step, "id": expected["id"]} for step, expected in zip(steps, STEPS)]
    assert clean == STEPS
    s, events = doc["summary"], doc["events"]
    assert s == events[-1]["summary"] and events[-1]["interrupted"] is True
    assert s["state"] == "fault" and s["stepId"] == steps[0]["id"] and s["strokeIndex"] == 2
    assert s["faultDevice"] == "pump" and s["interruptedMotion"] == "dispense" and s["phase"] == "delivery"
    assert s["requestedRateUlMin"] == 60 and s["requestedTargetUl"] == 0
    assert s["valvePort"] == s["interruptedPort"] == 1 and s["chipRinseVolumeUl"] == 0
    assert s["formalVolumeUl"] == 249  # displayed progress only
    assert not any(e.get("stepId") == steps[1]["id"] or e.get("kind")=="step_completed" for e in events)
    intents = [(e["motion"],e["portId"]) for e in events if e.get("kind") == "motion_intent"]
    assert intents == [("select",2),("aspirate",2),("select",1),("dispense",1)]
    draw, = [e for e in events if e.get("kind")=="stroke_verified"]
    assert draw["direction"]=="aspirate" and draw["positionUl"]==250 and draw["strokeIndex"]==1
    hit = s["positionAnomaly"]
    assert (hit["raw"],hit["targetRaw"],hit["motion"],hit["movingAtTargetSamples"]) == (26844,0,1,5)
    assert hit["lastValidUl"] == hit["lastValidTargetUl"] == 0
    assert s["stopAttempted"] is True and s["stopAcknowledged"] is True
    stopped = s["postStopReadback"]
    assert stopped["samples"]==2 and stopped["reportedStopped"] is True and stopped["pumpMotion"]==0
    assert s["p1Monitoring"] == dict(windowMs=5000, verificationMs=1500, observations=16, resets=17)
    rows = wire063.checked(s["wireTrace"])
    assert [x["seq"] for x in rows] == list(range(7428,7556))
    pump, valve = "COM4", "COM5"
    pi, vi = (pump,27,PUMP), (valve,27,VALVE)
    p1 = (valve,1,[1,1])
    moving, idle = (pump,7,[1,1]), (pump,7,[1,0])
    outlier = (pump,3,[26844,0])
    # (port, register, expected FC03 data), except STOP which must echo exactly.
    initial = [(pump,3,[0,0]),moving,vi,p1,pi,outlier,moving,(pump,27,PUMP[:3]),
               (pump,8,None),pi,(pump,8,[0]),pi,(pump,8,[0]),pi,outlier,idle]
    probe = [vi,(valve,29,[1]),p1,pi,(pump,29,[512]),outlier,idle]
    expected = initial + probe*16
    assert len(expected)==len(rows)
    last = None
    for row,(port,reg,values) in zip(rows,expected):
        assert row["port"]==port and row["result"]=="ok"
        begin = datetime.fromisoformat(row["txAt"])
        end = datetime.fromisoformat(row["endAt"])
        assert begin < end and (last is None or last <= begin)
        last = end
        tx,rx = [bytes.fromhex(row[k]) for k in ("txHex","rxHex")]
        assert modbus.crc16(tx)==modbus.crc16(rx)==0
        decoded = modbus.decode_response(tx,rx)
        if values is None:
            assert row["seq"]==7436 and tx==rx==modbus.write_request(128,8,0)
        else:
            assert tx==modbus.read_request(128,reg,len(values)) and decoded==values
    recovery = doc["recoveryEvents"]
    assert [e["kind"] for e in recovery]==[
        "p8_selection_intent","p8_selection_verified","service_intent",
        "service_readback","service_operator_review","recovery_verified"]
    when = datetime.fromisoformat(s["endedAt"])
    for e in recovery:
        assert e["runId"]==doc["runId"]
        if e["kind"]!="recovery_verified":
            assert e["appVersion"]=="0.8.3"
        assert datetime.fromisoformat(e["time"]) > when
        when = datetime.fromisoformat(e["time"])
    request,selected,home,reply,confirm,closure = recovery
    for e in (request,selected):
        assert (e["fromPort"],e["toPort"],e["positionRaw"],e["targetUl"])==(1,8,26844,0)
        assert e["pumpWrites"]==0 and e["resumed"] is False
    assert request["intentSHA256"] == selected["intentSHA256"]
    assert home["operatorConfirmed"] is True and home["fromRaw"]==26844
    assert home["serviceId"]==reply["serviceId"]==confirm["serviceId"]
    assert home["action"]==reply["action"]==confirm["action"]=="home"
    assert all(x["valvePort"]==8 for x in (home,reply,confirm,closure))
    assert reply["acknowledged"] is True and reply["samplesRead"]==reply["verifiedSamples"]==2
    assert all(reply["lastSample"][k]==0 for k in ("positionUl","targetUl","motion"))
    assert confirm["physicalStop"] is True and confirm["referenceConfirmed"] is True
    assert closure["operatorConfirmed"] is True and closure["pumpPositionUl"]==0
    print("PASS V0.8.3 original 7428-7555, 128 exchanges, TX/RX CRC and all values matched.")
    print("PASS P1 STOP ACK, two standstill samples, 16 full probes at 26844/0, no alarms.")
    print("PASS Later manual P8 return, two zero samples, no rinse or automatic resume. Delivery unknown.")
    # A timing estimate only. The seven-read probe had a different inter-round wait.
    widths = [(datetime.fromisoformat(rows[i+6]["endAt"])-datetime.fromisoformat(rows[i]["txAt"]))
              .total_seconds()*1000 for i in range(16,len(rows),7)]
    for count in (6,5):
        estimates=[sum(widths[i:i+count])+5*60 for i in range(len(widths)+1-count)]
        print("Estimate using measured row widths, %d rows + 5 x 60 ms: %.3f to %.3f ms." %
              (count,min(estimates),max(estimates)))
    return clean


def simulate(steps, case, allowed, switch, home, resume):
    """Feed synthetic replies into the production runner with two memory-backed ports."""
    import test_p1waste085 as mock
    test=TestCase()
    try:
        t,s,a = mock.simulate(test, mode=case, allowed=allowed, comm=True, steps=deepcopy(steps))
        assert a["appVersion"]=="1.0.0" and a["acknowledgements"].get("autoP1WasteRecovery",False) is allowed
        assert t.commands.count(mock.STOP)==1
        assert t.commands.count(mock.SWITCH)==int(switch)
        assert t.commands.count(mock.HARD)==len(t.homes)==int(home)
        assert t.commands.count(mock.NEXT)==int(resume)
        assert t.commands.count(("COM4",4,250))==t.commands.count(("COM4",4,0))==1+int(resume)
        expected=[("COM5",2,2),("COM4",7,2),("COM4",4,250),("COM5",2,1),("COM4",7,1),("COM4",4,0),mock.STOP]
        if switch:
            expected.append(mock.SWITCH)
        if home:
            expected.append(mock.HARD)
            assert t.homes==[("auto_p1_waste_085",8,8,26844,0,0,0,0,2)]
        if resume:
            expected.extend([mock.NEXT,("COM4",7,2),("COM4",4,250),("COM5",2,1),("COM4",7,2),("COM4",4,0)])
        assert t.commands==expected
        events=a["events"]
        reviews=[x for x in events if x.get("kind")=="automatic_zero_review"]
        assert len(reviews)==int(resume)
        if not resume:
            assert s["state"] in ("fault","stopped","interrupted") and a["archiveState"]=="incomplete"
            assert t.runner.record.marker.exists() and not t.journal and s["chipRinseVolumeUl"]==0
            assert not any(e.get("stepId")==steps[1]["id"] for e in events)
        else:
            assert s["state"]=="completed" and a["archiveState"]=="complete"
            assert s["chipRinseVolumeUl"]==250 and s["autoP1WasteCount"]==1
            assert not t.runner.record.marker.exists()
            assert t.journal==[["automatic_zero_review","stroke_verified","step_completed","motion_intent"]]
            assert [x["stepId"] for x in events if x.get("kind")=="step_completed"]==[x["id"] for x in steps]
            strokes=[x for x in events if x.get("kind")=="stroke_verified"]
            assert [(x["strokeIndex"],x["portId"]) for x in strokes]==[(1,2),(2,1),(3,7),(4,1)]
            assert strokes[1]["p1WasteReviewed"] is True and strokes[1]["endPort"]==8
            assert strokes[1]["volumeConfirmed"] is reviews[0]["volumeConfirmed"] is False
            proof=reviews[0]["evidence"]["p1Waste"]
            assert proof["homeSent"] is home and len(proof["rounds"])==6
            for row in proof["rounds"]:
                assert row["pump"]==PUMP and row["valve"]==VALVE
                assert row["valvePort"]==row["valveTarget"]==8
                assert row["raw"]==row["targetRaw"]==row["motion"]==row["pumpAlarm"]==row["valveAlarm"]==0
            if case=="sixth":
                assert proof["reviewResets"][0]["discarded"]==5
        print("PASS simulated",case,"authorized",allowed,"P8",int(switch),"HOME",int(home),"rinse",int(resume))
    finally:
        test.doCleanups()


def main():
    source=Path(__file__).resolve().parents[1]
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flow",type=Path,nargs="?",default=source)
    parser.add_argument("--archive",type=Path)
    args=parser.parse_args()
    if not __debug__:
        parser.error("Run without -O.")
    payload=(args.flow/"payload").resolve()
    sys.path[:0]=[str(payload/"app"),str(payload/"vendor"),str(source/"tests")]
    import desktop,executor,modbus,p1waste085
    assert desktop.VERSION=="1.0.0"
    for module in (desktop,executor,modbus,p1waste085):
        assert Path(module.__file__).resolve().is_relative_to(payload/"app")
    steps=original(json.loads(args.archive.read_bytes())) if args.archive else STEPS
    if not args.archive:
        print("Original archive not supplied. Using the anonymous recipe only.")
    print("V1.0.0 virtual-time simulations. New replies are hypothetical. No hardware or real serial I/O.")
    simulate(steps,"home",False,False,False,False)
    for case in ("zero","late_zero","home","sixth"):
        simulate(steps,case,True,True,case in ("home","sixth"),True)
    for case in ("stop_lost","switch_lost","switch_wrong","switch_held","switch_alarm",
                 "switch_motion","cancel_switch","home_lost","post_bad","post_alarm","cancel_home","lost_after"):
        simulate(steps,case,True,case!="stop_lost",case in ("home_lost","post_bad","post_alarm","cancel_home","lost_after"),False)
    print("PASS 17 synthetic cases, 4 resumed, 13 held or cancelled. No duplicate actuation.")


if __name__=="__main__":
    main()
