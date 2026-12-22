"""Offline, response-clock model of a 250 uL wash ending at P8.

Run once per trusted, unpacked application on the same archived V0.6.7 run:
    python -I -B audit/replay_zero069.py --root . --tests tests --archive path.json

No real ports. The V0.6.7 archive supplies the original sequence and two
per-register timing profiles. It does not reveal when 26844 first appeared
between valid responses, how long it lasted or what would have happened
without STOP. All pump trajectories, reply timing outside this short interval,
and reactions to a different polling schedule are simulations. Endpoints are
evaluated from virtual response times, not from request counts. Does not
alter controller timeouts or interlocks. Do not distribute the source log.
"""
from argparse import ArgumentParser
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
from statistics import median
import sys
from types import SimpleNamespace
from unittest.mock import patch

PUMP, VALVE = "COM4", "COM5"
GUARD = 3.5 * 11 / 9600


def require(expr, msg):
    if not expr:
        raise AssertionError(msg)


def delta(end, start):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def capture(path):
    import modbus
    d = json.loads(path.read_bytes())
    step, = d["projectSnapshot"]["steps"]
    require(d["appVersion"] == "0.6.7" and step["type"] == "wash" and
            [step[k] for k in ("washPort", "wastePort", "volumeUl", "cycles",
                                "aspirateFlowUlMin", "flowUlMin")] == [7, 8, 250, 1, 60, 120],
            "Expected the original P7 60 / P8 120 wash archive.")
    s = d["summary"]
    require(s["state"] == "fault" and s["positionAnomaly"]["raw"] == 26844
            and s["positionAnomaly"]["motion"] == 1, "Different incident")
    trace = s["wireTrace"]
    require([r["seq"] for r in trace] == list(range(7284, 7412)), "Incomplete trace")
    rows = {row["seq"]: row for row in trace}
    replies, delays = {}, defaultdict(list)
    for i, row in rows.items():
        tx, rx = (bytes.fromhex(row[k]) for k in ("txHex", "rxHex"))
        require(row["result"] == "ok" and tx[0] == 128 and modbus.crc16(tx) == 0,
                "Bad original request")
        replies[i] = modbus.decode_response(tx, rx)
        delays[(row["port"], tx)].append(row["elapsedUs"] / 1e6)
        if tx[1] == 6:
            require(i == 7392 and row["port"] == PUMP and tx == modbus.write_request(128,8,0),
                    "Unexpected write in trace")
    for i, value, motion in ((7374, 1, 1), (7379, 0, 1), (7384, 0, 1), (7389, 26844, 1),
                              (7398, 0, 0), (7403, 0, 0), (7408, 0, 0)):
        for j, reg, expected in ((i, 3, [value,0]), (i+1, 7, [2,motion])):
            require(rows[j]["port"] == PUMP
                    and bytes.fromhex(rows[j]["txHex"]) == modbus.read_request(128, reg, 2)
                    and replies[j] == expected, "Unexpected endpoint pair")
    # Terminal timing profiles use intervals between response completions. Subtract
    # the original application pause before valve identity and the RTU guard
    # because these are simulated by the actual program. Other scheduling,
    # transport and USB latency are lumped into the modeled reply delay.
    profiles = []
    for start in (7379, 7384):
        latencies = {}
        for i in range(start+1, start+6):
            row = rows[i]
            key = (row["port"], bytes.fromhex(row["txHex"]))
            was_pause = key == (VALVE, modbus.read_request(128, 27, 5))
            latency = delta(row["endAt"], rows[i-1]["endAt"]) - GUARD - (.060 if was_pause else 0)
            require(0 < latency < .05 and key not in latencies, "Bad timing data")
            latencies[key] = latency
        profiles.append(latencies)
    t1 = round(1e6 * delta(rows[7384]["endAt"], rows[7379]["endAt"]))
    raw = round(1e6 * delta(rows[7389]["endAt"], rows[7379]["endAt"]))
    print("Archive, measured: 0/0 moving at 0 and %.3f ms; 26844/0 moving at %.3f ms." % (t1/1000,raw/1000))
    print("STOP on wire %.3f ms after motion reply. Three stationary 0/0 pairs followed STOP." %
          (delta(rows[7392]["txAt"], rows[7390]["endAt"])*1000))
    return {k:median(v) for k,v in delays.items()}, profiles, t1, raw


def run(version, record, case, onset_us):
    import executor, modbus, test_auto036, wire063
    delays, profiles, threshold, _ = record
    test = test_auto036.LinkedFlow()
    test.setUp()
    try:
        test.project["steps"] = [dict(type="wash", id="zero", washPort=7, wastePort=8,
                                     volumeUl=250, cycles=1, aspirateFlowUlMin=60, flowUlMin=120)]
        test.runner.app_version = version
        def sleep(dt):
            test.t += dt
        modbus.time.sleep = sleep
        test.enterContext(patch.object(executor,"time",SimpleNamespace(monotonic=lambda:test.t, sleep=sleep)))
        test.enterContext(patch.object(wire063,"perf_counter_ns",lambda:round(test.t*1e9)))
        zero = draw = dispense = stop = crc_at = None
        positions, motions, waits = [], [], []
        def elapsed():
            return round((test.t-zero)*1e6) if zero is not None else -1
        def wait(dt):
            if zero is not None and stop is None:
                waits.append(round(dt*1e6))
            test.advance(dt)
        test.runner.wait = wait

        def receive(port, reg, count):
            nonlocal zero
            key = port, modbus.read_request(128,reg,count)
            delay = delays.get(key, .026)
            if zero is not None and stop is None:
                delay = profiles[int(elapsed() >= threshold)].get(key,delay)
            sleep(delay)
            if port != PUMP or draw is None:
                return
            if stop is not None:
                test.pump.update({3:0, 8:0})
                return
            if dispense is None:
                # Synthetic draw at 1 uL/s; no recorded position tail is available.
                age = test.t - draw
                test.pump.update({3:min(250,int(age)), 8:int(age < 250)})
                return
            # Synthetic integer ramp at 2 uL/s. Use the first returned 0/0 as
            # t=0 in all models. Do not adjust the new runner's polling phase.
            pos = max(0,int(250-2*(test.t-dispense)))
            if zero is None and reg == 3 and pos == 0:
                zero = test.t
            age = elapsed()
            if zero is None:
                moving = 1
            else:
                moving = int(case != "stationary" and not (case == "settles" and age >= onset_us))
                if case == "moving-26844" and age >= onset_us:
                    pos = 26844  # sustained from simulated onset through STOP
            test.pump.update({3:pos,8:moving})
            if test.runner.status.get("motion") != "dispense":
                return  # Exclude the ordinary end-of-step audit from cadence.
            if zero is not None and reg == 3:
                positions.append((age,pos))
            if zero is not None and reg in (7,8) and reg+count > 8:
                motions.append((age,moving))

        def respond(port, reg, tx, rx):
            nonlocal draw, dispense, stop, crc_at
            if tx[1] == 6:
                if port == PUMP and reg == 8:
                    stop = elapsed()
                sleep(delays.get((port,tx),.026))
                if port == PUMP and reg == 4:
                    if int.from_bytes(tx[4:6],"big") == 250:
                        draw = test.t
                    else:
                        dispense = test.t
            elif (case == "crc" and crc_at is None and port == PUMP and reg == 3
                  and elapsed() >= onset_us and stop is None):
                crc_at = elapsed()
                return rx[:-1] + bytes([rx[-1]^1])
            return rx

        test.rig.on_read = receive
        test.rig.filter = respond
        success = case in ("stationary","settles")
        state = test.execute(state="completed" if success else "fault")
        summary = test.runner.archive(state["runId"])["summary"]
        expected = [(VALVE,2,7),(PUMP,7,1),(PUMP,4,250),(VALVE,2,8),(PUMP,7,2),(PUMP,4,0)]
        require(test.commands == expected + ([] if success else [(PUMP,8,0)]), "Unexpected write(s)")
        require(bool(state["recoveryRequired"]) != success and not summary["physicalStopConfirmed"],
                "Bad recovery or physical state claim")
        require(len(positions)>=2 and motions[0][1]==int(case!="stationary"), "Expected initial zero")
        if version=="0.6.8":
            require(positions[1][0]==threshold, "Baseline first interval differs from archive")
        else:
            require(0 < positions[1][0] < threshold, "No early monitoring in this model")
        if success:
            require(stop is None and len(motions)>=2 and all(not m for _,m in motions[-2:])
                    and summary["state"]=="completed" and state["matchingPumpSamples"]>=2,
                    "Missing stopped confirmation")
            require(motions[-1][0]-motions[-2][0] >= 60000, "Stationary samples too close")
        else:
            require(stop is not None and summary["state"]=="fault" and summary["stopAcknowledged"],
                    "Original fault must remain incomplete")
        if case == "moving-26844":
            error=summary["positionAnomaly"]
            require(positions[-1][1]==26844 and error["raw"]==26844 and error["motion"]==1
                    and "zeroReview" not in summary and summary["postStopReview"]["samples"]==3,
                    "Out-of-range moving reading may not be accepted")
            # Exactly one safety identity check between the bad motion read and STOP.
            i = next(i for i,(port,f) in enumerate(test.rig.frames) if port==PUMP and f[1]==6
                     and int.from_bytes(f[2:4],"big")==8)
            require(test.rig.frames[i-3:i]==[(PUMP,modbus.read_request(128,r,n))
                    for r,n in ((3,2),(7,2),(27,3))], "Unexpected extra query before STOP")
            require(0 < stop - motions[-1][0] < 50000, "STOP delayed after moving anomaly")
        if case == "crc":
            require(crc_at is not None and positions[-1][0]==crc_at and stop > crc_at,
                    "CRC should abort immediately")
        if case == "still-moving":
            require(waits[:7]==([15000]*4+[60000]*3 if version=="0.6.9" else [60000]*7),
                    "Wrong fast polling schedule")
            require(8e6 < stop < 9e6 and not state.get("matchingPumpSamples"),
                    "Unexpected deadline or release of moving pump")
        extra = ""
        if case == "moving-26844":
            extra = " onset=%.3f detected=%.3f lag=%.3f motion-to-STOP=%.3f" % (
                onset_us/1000,positions[-1][0]/1000,(positions[-1][0]-onset_us)/1000,
                (stop-motions[-1][0])/1000)
        print("%-14s %-9s first-gap=%7.3f positions=%2d STOP=%s%s" % (
            case,state["state"],positions[1][0]/1000,len(positions),
            "-" if stop is None else "%.3f"%(stop/1000),extra))
        return waits
    finally:
        try:
            test.tearDown()
        finally:
            test.doCleanups()


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path, required=True)
    p.add_argument("--tests",type=Path)
    p.add_argument("--archive",type=Path,required=True)
    args=p.parse_args()
    root=args.root.resolve()
    app=root/"payload"/"app"
    sys.path[:0]=[str(app),str(root/"payload"/"vendor"),
                  str(args.tests.resolve() if args.tests else root/"tests")]
    import desktop, executor
    version=desktop.VERSION
    require(Path(executor.__file__).resolve().parent==app and version in ("0.6.8","0.6.9"),
            "Unexpected release")
    record=capture(args.archive)
    print("Model, Flow %s: ms from first zero response. No physical device access."%version)
    print("Latency profiles are inferred, not measured software performance or hardware forecasts.")
    print("The true anomaly onset is unknown. Detection timing depends on polling phase.")
    print("STOP uses median frame durations + RTU guards, no USB reopen or scheduling jitter.")
    for case,onset in (("stationary",0),("settles",350000),("moving-26844",record[3]),
                       ("moving-26844",record[2]+1000),("moving-26844",350000),
                       ("still-moving",0),("crc",80000)):
        waits=run(version,record,case,onset)
        if case=="still-moving":
            print("Initial application waits (ms):", [v/1000 for v in waits[:7]])
    print("PASS. Seven simulated trajectories. No USB, firmware or Windows runtime tested.")


if __name__=="__main__":
    main()
