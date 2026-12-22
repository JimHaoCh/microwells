"""Compare two local exports at the instant of interruption, before later
recovery decisions. No operator approval or workspace is reconstructed.
Run with both original JSON paths. The App never accepts imports for release.
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys


def check(x):
    import outcome080
    from desktop import guidance077, quick070, timeout078
    from desktop.progress070 import _rows
    from run_record import encoded

    original = encoded(x)
    events, s = x["events"], x["summary"]
    assert x["mode"] == "hardware-position-derived" and x["archiveState"] == "incomplete"
    assert s["state"] == "fault" and s == events[-1]["summary"] and events[-1]["interrupted"] is True
    assert s["interruptedPort"] == s["valvePort"] == 1 and s["interruptedMotion"] == "dispense"
    assert s["pumpPositionUl"] == s["pumpTargetUl"] == 0 and s["pumpMotion"] == 1
    assert s["stopAttempted"] is True and s["physicalStopConfirmed"] is False
    rows, complete, _ = _rows(x["projectSnapshot"], events)
    pending = [r for r in rows if r["state"] == "pending"]
    assert complete == 2 and pending == [rows[-1]]
    last = pending[0]
    assert last["step"] == 3 and last["port"] == 1 and last["direction"] == "dispense"
    assert last["requested"] == 0 and last["rate"] == s["pumpSpeedUlSec"] * 60
    assert last["index"] == s["strokeIndex"] and last["stepId"] == s["stepId"]
    assert not any(e.get("kind") == "stroke_verified" and
                   e["strokeIndex"] == last["index"] for e in events)
    report = dict(s, mode=x["mode"], runId=x["runId"], recoveryRequired=True)
    assert guidance077.candidate(report) and quick070.level(report) == quick070.HOLD
    assert not timeout078.candidate(report)
    rec = x["recoveryEvents"]
    assert all(e["runId"] == x["runId"] for e in rec)
    assert all(datetime.fromisoformat(a) < datetime.fromisoformat(b) for a,b in
               zip([s["endedAt"]] + [e["time"] for e in rec[:-1]], [e["time"] for e in rec]))
    assert rec[-1]["operatorConfirmed"] is True and rec[-1]["pumpPositionUl"] == 0
    if x["appVersion"] == "0.8.0":
        assert not timeout078.incident(report)
        assert outcome080.classify(x["projectSnapshot"],s) == outcome080.ENDED
        assert last["phase"] == "delivery" and last["index"] == 6 and last["start"] == 120
        assert s["stopAcknowledged"] is True and s["postStopReadback"]["reportedStopped"] is True
        assert s["positionAnomaly"]["raw"] == s["postStopReview"]["last"]["raw"] == 26844
        assert [e["kind"] for e in rec] == [
            "p8_selection_intent","p8_selection_verified","service_intent",
            "service_readback","service_operator_review","recovery_verified"]
        assert all(e["fromPort"] == 1 and e["toPort"] == 8 and e["pumpWrites"] == 0 for e in rec[:2])
        assert rec[2]["operatorConfirmed"] is True and rec[2]["fromRaw"] == 26844
        assert all(e["serviceId"] == rec[2]["serviceId"] and e["valvePort"] == 8 and
                   e["action"] == "home" for e in rec[2:5])
        assert rec[3]["acknowledged"] is True and rec[3]["verifiedSamples"] == 2
        assert all(rec[3]["lastSample"][k] == 0 for k in ("positionUl","targetUl","motion"))
        assert rec[4]["physicalStop"] is True and rec[4]["referenceConfirmed"] is True
        assert rec[5]["valvePort"] == 8
        print("PASS V0.8.0 interrupted at P1, stopped 26844. Existing P8 guidance. Later operator-confirmed P8 home and equipment release.")
    else:
        assert x["appVersion"] == "0.8.1" and timeout078.incident(report)
        assert outcome080.classify(x["projectSnapshot"],s) is None
        assert last["phase"] == "chip_rinse" and last["index"] == 4 and last["start"] == 60
        assert s["stopWritePrevented"] is True and s["stopAcknowledged"] is False
        assert s["faultTransaction"] == dict(function=3,register=7,count=2,errorClass="NoResponse",noReply=True)
        assert "postStopReadback" not in s and "positionAnomaly" not in s
        assert [e["kind"] for e in rec] == ["recovery_verified"] and rec[0]["valvePort"] == 1
        assert not timeout078.incident(dict(report, recoveryEvents=rec))
        assert not timeout078.incident(dict(report, stopWritePrevented=False))
        print("PASS V0.8.1 interrupted at P1, STOP prevented. New read-only route. Later operator-confirmed P1 release without home.")
    assert encoded(x) == original


def main():
    if not __debug__:
        raise RuntimeError("Run without -O")
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extracted-payload",type=Path)
    parser.add_argument("originals",type=Path,nargs=2)
    args = parser.parse_args()
    payload = (args.extracted_payload or root/"payload").resolve()
    sys.path[:0] = [str(payload/"app"),str(payload/"vendor")]
    import desktop
    assert Path(desktop.__file__).resolve() == payload/"app/desktop/__init__.py"
    assert desktop.VERSION == "1.0.0"
    records = [json.loads(p.read_text(encoding="utf-8-sig")) for p in args.originals]
    assert {r["appVersion"] for r in records} == {"0.8.0","0.8.1"}
    for r in records:
        check(r)
    print("PASS same review entry, distinct routes, unverified delivery retained. No I/O to devices.")


if __name__ == "__main__":
    main()
