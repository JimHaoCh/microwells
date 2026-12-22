"""Read-only P8 recovery after a documented raw X1 dispense.

No service or serial write APIs are used here. Only the normal Runner
release can close the interruption, after its own independent final reads.
"""
from hashlib import sha256
import json

import executor
import manual034
import pump036
from modbus import NoResponse
from power_guard import PowerGuard
from run_record import encoded
from desktop import VERSION, bypass075 as route, rc_recover as rc, rc_route, recovery051 as svc, waste052 as waste


def require(ok):
    if not ok:
        raise ValueError("P8 零點或切閥證據不符，保留鎖定。P8 evidence changed. Lock retained.")


def zero_arrival(raw):
    """Arrival at P8 with a changed raw reading; never label the pump unchanged."""
    return encoded(dict(event="valve_p8_verified", intentSHA256=route._hash(raw),
        mode="ack_zero_readback", port=8, valveTarget=8, samples=2, pumpUnchanged=False,
        positionRaw=0, targetRaw=0, motion=0, pumpWrites=0, volumeConfirmed=False))


def _review(d, raw, token, when):
    return dict(kind="p8_zero_review", runId=d["runId"], appVersion=VERSION, time=when,
                fromPort=d["source"], toPort=8, positionRaw=0, targetRaw=0, motion=0,
                confirmedZero=True, physicalStop=True, referenceConfirmed=True, powerContinuous=True,
                deviceWrites=0, samples=3, pumpWrites=0, resumed=False, volumeConfirmed=False,
                intentSHA256=route._hash(raw), routeSHA256=token,
                message="異常讀值自行恢復", speedRaw=d["speed"])


def evidence(folder, r):
    """Allow exactly this arrival and, on a retry, past zero-only reviews.
    A pending or even a completed service is outside this path.
    """
    ev = r._evidence
    c = ev.check
    require(r.kind == "run" and r.x1 and not ev.offline and ev.route_token and
            c.run_id and r.port == c.port == 8 and
            r.position == c.position == r.target == r.motion == r.alarm == 0 and
            c.pump == executor.X1_PUMP and c.valve == manual034.TYPE_ONE and
            ev.markers[1] is None and ev.speed in (1,2) and
            rc._markers(folder, rc_route._english) == ev.markers and
            waste.token(folder,r) == ev.route_token and waste.stage(folder,r) in ("home","zero"))
    raw, d, arrival = waste._proof(folder,r)
    require(d.get("event") == route.EVENT and d["source"] in range(1,8) and
            d["speed"] == ev.speed and ev.service_token == (None, d["epoch"]) and
            rc.service_token(folder) == ev.service_token and waste._has(arrival))
    rec = ev.runner.record
    log = rec._read_recovery(c.run_id)
    events = log.get("recoveryEvents", [])
    require(not log.get("recoveryEventsDamaged") and len(events) >= 2)
    # A successful verification may still have an intact hardware marker
    # after a filesystem error. Require a new consent and all new reads.
    for i, e in enumerate(events[2:],2):
        if e.get("kind") == "p8_zero_review":
            require(e == _review(d,raw,ev.route_token,e["time"]))
        else:
            verified = e.get("kind") == "recovery_verified"
            extra = {"valvePort","pumpPositionUl"} if verified else {"error"}
            require(i > 2 and events[i-1].get("kind") == "p8_zero_review" and
                    (verified and e.get("pumpPositionUl") == 0 and e.get("valvePort") == 8
                     or e.get("kind") == "recovery_failed" and isinstance(e.get("error"),str))
                    and e.get("wiring") == "isolated" and e.get("changeConfirmed") is False
                    and e.get("originalAvailable") is True and
                    e.get("operatorConfirmed") is True and e.get("connectionChanged") is False and
                    e.get("connection") == rec.read_connection(c.run_id) and
                    set(e)==extra | {"time","kind","runId","connection","wiring","operatorConfirmed",
                                    "originalAvailable","connectionChanged","changeConfirmed"})
    return d, raw, events


def arm(folder, r, cancel, tr, prior_digest):
    ev = r._evidence
    d, raw, events = evidence(folder,r)
    manual034._wait(cancel,tr)
    require(sha256(encoded(events)).hexdigest()==prior_digest)
    entry = _review(d, raw, ev.route_token, svc._now())
    ev.locked_record.record_recovery(d["runId"],entry)
    expected = events + [entry]
    require(evidence(folder,r)[2] == expected)
    manual034._wait(cancel,tr)
    return sha256(encoded(expected)).hexdigest()


def release(args, r, project, review_digest, verify, tr, power):
    config, wiring, folder, runner, cancel, _ = args
    ev = r._evidence
    c = ev.check

    def check():
        manual034._wait(cancel,tr)
        power.check()
        require(wiring=="isolated" and runner is ev.runner and not rc._scope(folder,runner,tr)
                and waste.mapped(project,config) and pump036._bind(config,False)==c.binding
                and runner.snapshot().get("runId")==c.run_id and
                runner.record.read_connection(c.run_id)==executor.connection_details(config)
                and sha256(encoded(evidence(folder,r)[2])).hexdigest()==review_digest)
        verify()
        manual034._wait(cancel,tr)
        power.check()

    def veto(driver, port):
        require(port == 8 and getattr(driver,"_identity",None)=={"pump":c.pump,"valve":c.valve})
        check()

    with runner.lock:
        check()
        runner.recover(config,wiring,True,allow_x1=True,expected_speed=ev.speed,before_release=veto)
    return tr("異常讀值自行恢復。P8 唯讀核對通過，已解鎖。未執行復位，原實驗仍為中斷。",
              "P8 zero confirmed by read-only checks. Released without homing. The run remains interrupted.")


def supervised(worker, tr):
    """Monitor the host from consent through all rereads and durable audit.
    The operator independently confirms the controller's 24 V supply.
    """
    power = PowerGuard()
    released = False
    warning = ""
    try:
        power.start()
        outcome = worker(power)
        released = True
    finally:
        try:
            power.close()
        except RuntimeError:
            if not released:
                raise
            warning = tr(" 請檢查 Windows 睡眠設定，未能還原先前狀態。",
                         " Check Windows sleep settings. The previous state could not be restored.")
    return outcome + warning


def poll_arrival(pump, valve, expected, cancel, guard, tr, singles):
    """Only on acknowledged P8 selection, within the original 8 s deadline.

    Maintain 0.7.5's two valve polls plus final complete check for persistent
    raw values. Allow one 26844 -> 0 transition only at verified P8/P8.
    A zero receipt never doubles as authority to home or release.
    """
    pid, vid, _, _, _, speed, _ = expected
    count, delay, zero = 0, manual034.FIRST_POLL, False
    for _ in range(32):
        manual034._wait(cancel,tr,min(delay,guard()))
        full = count >= 2
        if full:
            p, v, current, pos, target, rate, motion = rc._sample(pump,valve,tr)
            require(p == pid and v == vid and current == 8)
            require(singles(pump) == (pos,target,rate,motion))
            pump.require_quiet()
            valve.require_quiet()
        else:
            require(manual034._identity(pump,True,tr) == pid)
            pos, target = pump.read_registers(3,2)
            rate, motion = pump.read_registers(7,2)
            require(target == 0 and rate == speed and
                    ((pos == 26844 and not zero and motion == 0)
                     or (pos == 0 and motion in (0,1))))
            try:
                require(manual034._identity(valve,False,tr) == vid)
                current, goal = valve.read_registers(1,2)
            except NoResponse:
                if zero or pos == 0:
                    raise
                count, delay = 0, manual034.RECHECK_DELAY
                continue
            require(0 <= current <= 8 and goal == 8)
        guard()
        require(target == 0 and rate == speed)
        if pos == 0:
            require(current == 8 and motion in (0,1))
            if not zero:
                zero, count = True, 0
            if motion:
                require(count == 0)
                delay = manual034.POLL_INTERVAL
                continue
        else:
            require(not zero and pos == 26844 and motion == 0)
        if full and count >= 2:
            return zero
        count = count + 1 if current == 8 else 0
        delay = manual034.POLL_INTERVAL if count < 2 else 0
    raise manual034._expired(tr)
