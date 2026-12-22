"""Offline endpoint replay. Use only a trusted, extracted release and its tests.

python3 -I -B audit/replay_068.py --root ../v066 --tests ../v066/tests --archive path.json
python3 -I -B audit/replay_068.py --root . --tests tests --archive path.json

The input is read-only. Do not distribute the original archive. No serial
backend is loaded. Replay the 33 final position/target replies and paired
speed/motion observations using their relative transmit times as lower bounds.
Do not force a particular polling interval or bypass application deadlines.
The approach, other reads, transport timing, all data after the lost response,
the 120-uL variant, endpoint releases and fault variations are simulations. In particular the
original archive has NO final pump-position measurement after the silence.
"""
from argparse import ArgumentParser
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch


def check(condition, detail):
    if not condition:
        raise AssertionError(detail)


def stamp(row):
    return datetime.fromisoformat(row["txAt"])


def capture(path, modbus):
    d = json.loads(path.read_bytes())
    q, = d["projectSnapshot"]["steps"]
    check(d["appVersion"] == "0.6.5" and q["type"] == "wash" and
          (q["washPort"], q["wastePort"], q["volumeUl"], q["cycles"],
           q["aspirateFlowUlMin"], q["flowUlMin"]) == (7, 8, 250, 1, 120, 120),
          "Expected the 250 uL wash capture")
    check(d["events"][0]["initialValvePort"] == 1 and
          sum(e.get("kind") == "valve_read_retry" for e in d["events"]) == 2,
          "Unexpected initial state")
    s = d["summary"]
    rows = s["wireTrace"]
    check(len(rows) == 128 and s["state"] == "fault" and s["pumpPositionUl"] == 249
          and s["pumpTargetUl"] == 250 and s["pumpMotion"] == 1 and s["strokeIndex"] == 1,
          "Wrong interruption")
    a = []
    for index, row in enumerate(rows):
        tx, rx = (bytes.fromhex(row[k]) for k in ("txHex", "rxHex"))
        check(not modbus.crc16(tx) and (not rx or not modbus.crc16(rx)), "Invalid original CRC")
        if not rx:
            check(row["seq"] == 2484 and row["result"] == "NoResponse", "Unexpected omission")
        if row["port"] == "COM4" and tx == modbus.read_request(128, 3, 2):
            if not rx:
                silent = row
            else:
                motion = rows[index+1]
                velocity = bytes.fromhex(motion["rxHex"])
                mtx = bytes.fromhex(motion["txHex"])
                check(motion["port"] == "COM4" and mtx == modbus.read_request(128, 7, 2)
                      and modbus.decode_response(mtx, velocity) == [2, 1], "Unexpected speed")
                position, target = modbus.decode_response(tx, rx)
                check(target == 250, "Unexpected target")
                a.append((row, position, rx, motion, velocity))
    check(len(a) == 33 and a[0][1] == 237 and a[-1][1] == a[-2][1] == 249,
          "Lost or unexpected position samples")
    check(a[-1][0]["seq"] == 2479 and silent["seq"] == 2484, "Wrong event order")
    print("Input: 33 position and 33 speed/motion replies, 237..249/250, 2/1.")
    print("Last two position replies %.3f ms apart. FC03 0003 loss %.3f ms, 0 bytes." % (
        1000*(datetime.fromisoformat(a[-1][0]["endAt"])-datetime.fromisoformat(a[-2][0]["endAt"])).total_seconds(),
        silent["elapsedUs"]/1000))
    return a, silent, [r for r in rows if 2365 <= r["seq"] < 2484]


def scenario(version, record, n, variant):
    import executor, modbus
    import test_auto036, test_manual034
    t = test_auto036.LinkedFlow()
    t.setUp()
    try:
        first, second = "COM4", "COM5"
        data, silence, trace = record
        exact = 0
        replay = True
        skew = 0
        new = version in ("0.6.6","0.6.7","0.6.8","0.6.9","0.6.10","0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7")
        t.runner.app_version = version
        t.check = replace(t.check, position=1)
        t.valve.update({1:1, 2:1})
        t.project["steps"] = [dict(type="wash", id="wash-test", washPort=7,
                                  wastePort=8, volumeUl=n, cycles=1,
                                  aspirateFlowUlMin=120, flowUlMin=120)]
        t.enterContext(patch.object(executor, "time", SimpleNamespace(
            monotonic=lambda: t.t, sleep=lambda dt: setattr(t, "t", t.t+dt))))
        # Honour the RTU guard and driver's requested read timeout.
        modbus.time.sleep = lambda dt: setattr(t, "t", t.t+dt)
        old_read = test_manual034.Wire.read
        def read(wire, size):
            r = old_read(wire, size)
            if not r:
                t.t += wire.timeout
            return r
        t.enterContext(patch.object(test_manual034.Wire, "read", read))
        active = stop_seen = False
        selected = switched = False
        valve_loss = k = paired = shots = dropped = 0
        after = []
        active_retry = []
        stale_insertions = []
        missed_at = None
        start = base = lossy_wire = None
        position_frame = motion_frame = None
        def ingest(port, reg, count):
            nonlocal k, base, position_frame, motion_frame, shots
            if not active or port != first or reg != 3:
                return
            # Approximate integer-ramp approach. Start using captured pairs
            # near the first recorded complete sample.
            # Start at the same valve-poll phase as the capture. Earlier
            # synthetic positions are monotonic and never exceed 237.
            if not k and (t.t-start < (n-13)/2-.27 or t.t-t.runner.last_read["valve"] < .448):
                pos, moving = min(n-13,int(2*(t.t-start))), 1
            elif k < len(data):
                entry, raw, rx, mr, mx = data[k]
                if base is None:
                    base = t.t
                t.t = max(t.t, base + (stamp(entry)-stamp(data[0][0])).total_seconds())
                pos, moving = raw - (250-n), 1
                position_frame, motion_frame = (entry,rx), (mr,mx)
                k += 1
            else:
                if not shots:
                    t.t = max(t.t, base + (stamp(silence)-stamp(data[0][0])).total_seconds())
                shots += 1
                pos, moving = (n-1,0) if variant in ("stationary","lost-short","expiry-249") else (n,0)
                if variant in ("released","settles","reverts"):
                    # Synthetic device behavior after the final 249/250 pair.
                    # No such matched endpoint was recorded on the actual bench.
                    pos = n-1
                    released = (variant != "settles" or shots > 1) and (variant != "reverts" or shots < 3)
                    t.pump[4] = pos if released else n
            t.pump.update({3:pos, 8:moving})

        def intercept(port, reg, tx, rx):
            nonlocal start, active, selected, valve_loss, paired, dropped, stop_seen, lossy_wire
            nonlocal position_frame, motion_frame, exact, replay, skew, missed_at, switched
            if tx[1] == 6:
                if port == second:
                    selected = t.valve[1] == 7
                    switched = t.valve[1] == 8
                if port == first and reg == 4:
                    active = t.pump[4] == n
                    start = t.t
                if port == first and reg == 8:
                    active, stop_seen = False, True
                return rx
            if stop_seen:
                after.append((port, reg))
            if port == first and lossy_wire is not None and not switched and not stop_seen:
                active_retry.append((reg, int.from_bytes(tx[4:6], "big"), t.t))
                if variant == "stale" and not stale_insertions and not lossy_wire.closed:
                    # Stale, valid two-word position reply queued before a fresh
                    # response. This cannot safely be used to confirm position.
                    stale_insertions.append(True)
                    return data[-1][2] + rx
            # Reproduce the two earlier valve misses using synthetic empty
            # identity reads. The original record reports counts only.
            if selected and port == second and reg == 27 and valve_loss < 2:
                valve_loss += 1
                return b""
            # Align both devices to the complete recorded sequence while
            # requests match. If a new polling strategy diverges, continue
            # the 33 position/motion pairs and synthesize other requests.
            if active and base is not None and replay and exact < len(trace):
                row = trace[exact]
                if port == row["port"] and tx == bytes.fromhex(row["txHex"]):
                    target_clock = base + (stamp(row)-stamp(data[0][0])).total_seconds()
                    t.t = max(t.t, target_clock)
                    skew = max(skew, t.t-target_clock)
                    exact += 1
                    if port == first and reg == 3:
                        position_frame = None
                    if port == first and reg == 7:
                        motion_frame = None
                        paired += 1
                    if not (port == first and reg == 27 and paired == len(data) and variant == "id"):
                        if n == 250:
                            check(rx == bytes.fromhex(row["rxHex"]), "Unmatched frame")
                        t.t += row["elapsedUs"]/1e6
                        return rx
                else:
                    replay = False
            if active and port == first:
                if reg == 3 and position_frame is not None:
                    row, expected = position_frame
                    position_frame = None
                    if n == 250:
                        check(rx == expected, "Position reply differs from capture")
                    t.t += row["elapsedUs"] / 1e6
                    return rx
                if reg == 7 and motion_frame is not None:
                    row, expected = motion_frame
                    motion_frame = None
                    check(rx == expected, "Motion reply differs from capture")
                    t.t += row["elapsedUs"] / 1e6
                    paired += 1
                    return rx
                if reg == 3 and shots:
                    if shots == 1 and variant in ("single","repeat","cancel","lost-short","stale",
                                                   "expiry-249","expiry-250"):
                        if variant.startswith("expiry"):
                            # Simulate an OS stall that consumed the retry allowance.
                            t.t += silence["elapsedUs"]/1e6
                        dropped += 1
                        missed_at = t.t
                        lossy_wire, = [w for w in t.rig.wires if w.port == port and not w.closed]
                        if variant == "cancel":
                            t.runner.stop()
                        return b""
                    if shots > 1 and variant == "repeat":
                        dropped += 1
                        return b""
                    if shots == 1 and variant == "crc":
                        return rx[:-1] + bytes([rx[-1]^1])
                    if shots == 1 and variant == "late":
                        # The write completes, but a USB read returns too late.
                        t.t += .8
                        return rx
                if reg == 27 and paired == len(data) and not shots and not dropped and variant == "id":
                    dropped += 1
                    return b""
                if reg == 7 and variant in ("speed","speed-twice") and shots:
                    if not dropped:
                        missed_at = t.t
                        lossy_wire, = [w for w in t.rig.wires if w.port == port and not w.closed]
                    if not dropped or variant == "speed-twice":
                        dropped += 1
                        return b""
            t.t += .032 if reg == 27 else .026
            return rx
        t.rig.on_read = ingest
        t.rig.filter = intercept
        success = variant in ("normal", "id") or (variant in ("single","speed") and new)
        accepted = version in ("0.6.7","0.6.8","0.6.9","0.6.10","0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7") and variant in ("released","settles")
        success |= accepted
        expected = "completed" if success else "stopped" if variant == "cancel" else "fault"
        s = t.execute(state=expected)
        saved = t.runner.archive(s["runId"])["summary"]
        if variant == "single" and n == 250:
            print("Consecutive FC03 request/reply pairs matched from seq 2365: %d/119" % exact)
            print("Max virtual time slip vs original during this prefix: %.3f ms." % (skew*1000))
            if not new:
                check(exact == 119 and skew < .001, "Unexpected baseline replay divergence")
        check(k == paired == 33 and shots and valve_loss == 2, "Did not reach incident sequence")
        check(saved["state"] == expected and not saved["physicalStopConfirmed"], "Wrong archived state")
        expected_commands = [(second,2,7),(first,7,2),(first,4,n)] + (
            [(second,2,8),(first,7,2),(first,4,0)] if success else [(first,8,0)])
        check(t.commands == expected_commands, "Unintended writes: %s" % t.commands)
        if lossy_wire is not None:
            check(not any(size == 2 for reg, size, ts in active_retry),
                  "Ambiguous two-word pump response requested before valve transfer")
        if new and variant == "stale":
            check(stale_insertions, "Delayed frame case missed its injection")
        if new:
            retry_requested = variant in ("single","speed","stale","repeat","speed-twice","lost-short")
            check(saved.get("positionReadRetries", 0) == int(retry_requested), "Wrong data retry count")
            check(saved.get("pumpReadRetries", 0) == int(retry_requested or variant == "id"),
                  "Wrong combined retry count")
            if retry_requested:
                attempt = saved["lastPumpReadRetry"]
                loss = attempt["missedExchange"]
                reg = 7 if variant.startswith("speed") else 3
                check((loss["function"],loss["register"],loss["count"],loss["txBytes"],
                       loss["rxBytes"],loss["timeoutMs"]) == (3,reg,2,8,0,100),
                      "Missed query not accurately recorded")
                check(attempt["reason"] == ("verified_after_retry" if success else
                                             "stalled_short" if variant=="lost-short" else "recheck_failed"),
                      "Wrong archived retry outcome")
        if success:
            if accepted:
                a = saved["lastVolumeWarning"]
                run = t.runner.archive(s["runId"])
                check(a["accepted"] and a["requestedUl"]==n and a["positionUl"]==a["finalUl"]==n-1
                      and a["matchingSamples"]==3 and a["motion"]==0 and a["deltaUl"]==-1
                      and a["controllerTargetUl"]==n-1 and saved["volumeWarningCount"]==1,
                      "Release receipt missing")
                check([e["evidence"] for e in run["events"] if e.get("kind")=="draw_reconciled"]==[a],
                      "Wrong release event")
                check([e["pumpPositionUl"] for e in run["events"] if e.get("motion")=="dispense"]==[n-1],
                      "Discharge incorrectly started from the original goal")
            if variant in ("single","speed"):
                split = [(r,ts) for r,count,ts in active_retry if count==1 and r in (3,4,7,8)]
                check(all(sum(r==reg for r,ts in split) >= 2 for reg in (3,4,7,8)),
                      "Fewer than two post-loss split samples")
                elapsed = max(next(ts for r,ts in split if r==reg) for reg in (3,4,7,8))-missed_at
                check(0 < elapsed < .750, "Split verification outside original limit")
                proof = saved["pumpEndpointCheck"]
                check(proof["motion"] == 0 and proof["positionUl"] == proof["targetUl"] == n and
                      proof["register"] == reg and proof["elapsedMs"] < proof["budgetMs"] <= 750 and
                      attempt["freshRead"] and attempt["durationMs"] == proof["elapsedMs"],
                      "Missing bounded readback")
                print("First fresh pump+valve recheck %.3f ms of %.3f ms. Ambiguous paired reads: 0." %
                      (proof["elapsedMs"],proof["budgetMs"]))
            check(s["archiveState"] == "complete" and s["valvePort"] == 8 and s["pumpPositionUl"] == 0
                  and not s["recoveryRequired"] and s.get("matchingPumpSamples", 0) >= 2,
                  "Missing confirmation or recovery lock active")
            check(shots >= 2 and dropped == int(variant != "normal" and not accepted), "Invalid retry")
        else:
            check(s["recoveryRequired"] and s["archiveState"]=="incomplete" and stop_seen
                  and saved["stopAcknowledged"] and saved["postStopReadback"]["samples"] == 2
                  and saved["postStopReadback"]["reportedStopped"] is
                      (None if new and variant in ("repeat","speed-twice") else True), "Invalid stop evidence")
            if new and variant == "lost-short":
                check(saved["pumpPositionUl"] == n-1 and saved["pumpTargetUl"] == n and
                      saved["pumpEndpointCheck"]["reason"]=="stalled_short" and not saved.get("faultTransaction")
                      and saved["volumeWarningCount"]==0,
                      "Pending target at the stroke deadline may not be accepted.")
            if variant == "single":
                check(saved["pumpPositionUl"] == n-1 and saved["pumpMotion"] == 1
                      and saved["faultTransaction"]["register"] == 3
                      and saved["faultTransaction"]["noReply"], "Original loss not reproduced")
            if variant in ("repeat","speed-twice"):
                check(dropped == (2 if new else 1), "Unexpected retry count")
                if new:
                    check(not after.count((first,3)) and not saved.get("postStopPosition"),
                          "Position evidence after ambiguous single-word loss")
            if new and variant.startswith("expiry"):
                obs = saved.get("postStopPosition", {})
                check(after.count((first,3)) == 2 and obs.get("samples") == 2 and
                      obs.get("state") == "observed" and obs["last"]["raw"] == int(variant[-3:]) and
                      obs["last"]["targetRaw"] == n and obs["last"]["motion"] == 0 and
                      saved["pumpPositionUl"] == n-1 and saved["pumpMotion"] == 1,
                      "Incorrect post-STOP diagnostic record")
            if variant in ("crc","late","cancel"):
                check(shots == 1, "Invalid retry despite non-retryable error or cancel")
        print("%3d %-11s %-9s  FC06=%d STOP=%d pump_miss=%d postSTOPpos=%d" % (
            n,variant,s["state"],len(t.commands),int(stop_seen), dropped,
            after.count((first,3))))
    finally:
        try:
            t.tearDown()
        finally:
            t.doCleanups()


def main():
    p = ArgumentParser()
    p.add_argument("--root", required=True, type=Path, help="Root containing payload/")
    p.add_argument("--tests", type=Path, help="Trusted tests path, default ROOT/tests")
    p.add_argument("--archive", required=True, type=Path, help="Read-only 250 uL wash archive")
    args = p.parse_args()
    root = args.root.resolve()
    app = root / "payload" / "app"
    sys.path[:0] = [str(app), str(root/"payload"/"vendor"),
                    str(args.tests.resolve() if args.tests else root/"tests")]
    import desktop, executor, modbus
    check(Path(executor.__file__).resolve().parent == app, "Unexpected payload")
    check(desktop.VERSION in ("0.6.5","0.6.6","0.6.7","0.6.8","0.6.9","0.6.10","0.7.0","0.7.1","0.7.2","0.7.3","0.7.4","0.7.5","0.7.6","0.7.7"), "Wrong software version")
    print("In-memory only. Microwell Flow",desktop.VERSION)
    record = capture(args.archive, modbus)
    for case in ("normal","single","repeat","stationary","lost-short","crc","late","stale","cancel","id",
                 "speed","speed-twice","expiry-249","expiry-250"):
        scenario(desktop.VERSION, record, 250, case)
    for case in ("normal","single","repeat","id"):
        scenario(desktop.VERSION, record, 120, case)
    for n in (250,120):
        for variant in ("released","settles","reverts"):
            scenario(desktop.VERSION, record, n, variant)
    print("PASS. All 24 scenarios. No physical port, firmware, UI or native Windows test.")


if __name__ == "__main__":
    main()
