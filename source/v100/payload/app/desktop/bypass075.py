"""Supervised valve-only diversion after a held X1 dispense.

Use the original per-interruption P8 latch. A raw position is NEVER a
quantity. An arrival proof is not a pump permit, even after a restart.
"""
import json
from time import monotonic

import manual034
import pump036
from modbus import write_request
from power_guard import PowerGuard
from run_record import encoded, write_new, manual_epoch
from desktop import (VERSION, rc_recover as rc, rc_route, waste052 as waste,
                     progress070, recovery051 as svc)

EVENT = "p8_raw_selection"
MAX_FINAL_SAMPLE_AGE = 2.0
_read, _hash = waste._read, waste._hash


def _require(condition):
    if not condition:
        raise ValueError("P8 復原證據不符，保留鎖定。P8 evidence changed. Keep locked.")


def offered(project, config, folder, r):
    if (not project or not waste.mapped(project, config) or r.port not in range(1, 8)
            or r._evidence.route_token or r._evidence.service_token[0]):
        return False
    try:
        return waste._origin(folder, r)[0] == r.port
    except waste._ERRORS:
        return False


def _intent(folder, r, speed, epoch, proof):
    ev, c = r._evidence, r._evidence.check
    source, snapshot = waste._origin(folder, r)
    _require(r.kind == "run" and r.x1 and c.capacity < 26844 and
             type(speed) is int and speed in (1, 2) and c.run_id and
             type(proof) is str and len(proof) == 64)
    return encoded(dict(event=EVENT, schema=2, source=source, destination=8, mode="home",
                        runId=c.run_id, snapshot=snapshot, scope=waste._paths(folder, r)[0].stem,
                        pump=c.pump, valve=c.valve, binding=c.binding, capacity=c.capacity,
                        positionRaw=26844, targetRaw=0, speed=speed, epoch=epoch, x1=True,
                        stopped=True, pressureClear=True, primed=True, wasteClear=True,
                        dispenseSHA256=proof, volumeConfirmed=False))


def _journal(r, raw, *, arrived, review=False, exact=True, zero=False):
    ev = r._evidence
    rid = ev.check.run_id
    record = ev.runner.record
    path = record.runs / (rid+".recovery.jsonl")
    _require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 2*1024*1024)
    log = record._read_recovery(rid)
    rows = log.get("recoveryEvents", [])
    need = 2 if arrived else 1
    _require(not log.get("recoveryEventsDamaged") and
             (len(rows) == need or not exact and len(rows) > need))
    for i in range(need):
        entry = rows[i]
        _require(entry.get("appVersion") in ("0.7.5", "0.7.6", "0.7.7", "0.7.8", "0.7.9",
                                            "0.7.10", "0.7.11", "0.7.12", "0.7.13", "0.7.14", "0.8.0", "0.8.1", "0.8.2", VERSION) and
                 entry == _event(r, raw, bool(i), review and bool(i), entry['time'],entry["appVersion"], zero and bool(i)))


def _event(r, raw, verified, review, when, version=VERSION, zero=False):
    d = json.loads(raw)
    return dict(kind="p8_selection_verified" if verified else "p8_selection_intent",
                runId=r._evidence.check.run_id, appVersion=version, time=when, mode="home",
                intentSHA256=_hash(raw), fromPort=d["source"], toPort=8,
                positionRaw=0 if zero else 26844, positionUl=None, targetUl=0, pumpWrites=0,
                readOnly=review, recoveryMode="p8_optical075", resumed=False)


def receipt(folder, r, raw, d, arrival, *, exact=False):
    """Check the sealed source and receipts even if already at mechanical zero."""
    ev = r._evidence
    _require(d.get("event") == EVENT and r.port == 8 and not r.motion and not r.alarm
             and raw == _intent(folder, r, d["speed"], d["epoch"], d["dispenseSHA256"]))
    record, rid = ev.runner.record, ev.check.run_id
    view = progress070.inspect(record, rid)
    _require(view["sealed"] and view["pending"] is not None and view["epoch"] == d["epoch"]
             and view["manual"] == manual_epoch(folder) and progress070.latest(record) == rid
             and _hash(encoded([view["proof"], view["epoch"], view["manual"]])) == d["dispenseSHA256"])
    if waste._has(arrival):
        from desktop import p8zero076
        data = _read(arrival)
        review = data == rc_route._receipt(raw, True)
        zero = data == p8zero076.zero_arrival(raw)
        _require(review or zero or data == rc_route._receipt(raw, False))
        _require(not zero or not exact)
        _journal(r, raw, arrived=True, review=review, exact=exact, zero=zero)
    else:
        _journal(r, raw, arrived=False)


def route(folder, r, *, exact=False):
    raw, d, arrival = waste._proof(folder, r)
    _require(d.get("event") == EVENT and waste.token(folder, r) == r._evidence.route_token)
    if exact:
        receipt(folder, r, raw, d, arrival, exact=True)
        _require((r.position, r.target, r._evidence.speed) == (26844, 0, d["speed"])
                 and r._evidence.service_token == (None, d["epoch"]))
    return d


def perform(config, folder, r, cancel, report, proof, review, verify, singles):
    """Called inside _checked_reading's exclusive workspace lock."""
    from desktop import p8zero076
    zero = False
    ev, tr = r._evidence, report.tr
    c = ev.check
    power = PowerGuard()
    intent, sent, arrival = waste._paths(folder, r)
    expected = (c.pump, c.valve, r.port, 26844, 0, ev.speed, 0)
    _require(r.position == 26844 and r.target == r.motion == r.alarm == 0 and
             not ev.service_token[0] and not report.sent)
    if review:
        _require(r.port == 8 and waste.stage(folder, r) == "review")
        raw = _read(intent)
        _require(route(folder, r, exact=True)["dispenseSHA256"] == proof)
    else:
        _require(ev.route_token is None and not waste.token(folder, r))
        raw = _intent(folder, r, ev.speed, ev.service_token[1], proof)
        _require(json.loads(raw)["source"] == r.port)

    def audit(verified):
        ev.locked_record.record_recovery(c.run_id, _event(r, raw, verified, review, svc._now(),zero=zero))
        _journal(r, raw, arrived=verified, review=review, zero=zero)

    def unchanged():
        manual034._wait(cancel, tr)
        with ev.runner.lock:
            ev.runner._require_inactive()
        _require(rc.service_token(folder) == ev.service_token and
                 pump036._bind(config, False) == c.binding and
                 _intent(folder, r, ev.speed, ev.service_token[1], proof) == raw)
        power.check()
        manual034._wait(cancel, tr)

    deadline = sampled_at = None
    def guard(write=False):
        manual034._wait(cancel, tr)
        power.check()
        if write:
            _require(not review and not report.sent and sampled_at is not None and
                     _read(sent) == waste._issued(raw) and _read(intent) == raw
                     and not waste._has(arrival))
            unchanged()
            _journal(r, raw, arrived=False)
            verify(issued=raw)
            manual034._wait(cancel, tr)
            power.check()
            _require(0 <= monotonic() - sampled_at <= MAX_FINAL_SAMPLE_AGE)
        if deadline is not None:
            left = deadline-monotonic()
            if left <= 0:
                raise manual034._expired(tr)
            return left

    def sample():
        _require(rc._sample(pump, valve, tr) == expected and singles(pump) == (26844, 0, ev.speed, 0))
        pump.require_quiet()
        valve.require_quiet()

    try:
        power.start()
        unchanged()
        verify()
        if not review:
            with pump036._Bus(config["pump"], report, guard) as pump, \
                    pump036._Bus(config["valve"], report, guard) as valve:
                sample()
                manual034._wait(cancel, tr, .08)
                unchanged()
                with waste._selection(intent, sent, arrival, raw, report):
                    sample()
                    unchanged()
                    verify()
                    _require(_read(intent) == raw and not waste._has(sent) and not waste._has(arrival))
                    # Reserve at most one switch, then sample both devices
                    # AFTER every fsync. A reservation never proves movement.
                    write_new(sent, waste._issued(raw))
                    audit(False)
                    unchanged()
                    sampled_at = monotonic()
                    sample()
                    valve.writes = [write_request(valve.address, 2, 8)]
                    valve.write_register(2, 8)
                    deadline = monotonic() + manual034.TIMEOUT
                    zero = p8zero076.poll_arrival(pump,valve,expected,cancel,guard,tr,singles)
        unchanged()
        guard()
        _require(_read(intent) == raw and _read(sent) == waste._issued(raw) and not waste._has(arrival))
        _journal(r, raw, arrived=False)
        if review:
            verify()
        receipt_bytes = p8zero076.zero_arrival(raw) if zero else rc_route._receipt(raw, review)
        write_new(arrival, receipt_bytes)
        _require(_read(arrival) == receipt_bytes)
        audit(True)
        if zero:
            return tr("P8 到位後讀到 0／0，將重新唯讀核對。未送出柱泵指令。",
                      "P8 arrived at 0/0. Rechecking read-only. No pump command sent.")
        return tr("已核對 P8，未操作柱泵。將重新讀取柱塞位置。",
                  "P8 verified. No pump command. Rechecking position.")
    except Exception as exc:
        if report.sent or waste._has(sent):
            raise ValueError(tr("P8 切換待核對，不會重送。現場確認停穩後請重新讀取。 ",
                                "P8 verification pending. Do not resend. Recheck after physical stop. ")+str(exc)) from exc
        raise
    finally:
        power.close()
