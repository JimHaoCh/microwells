"""Single, supervised P0 to P8 selection during an interrupted manual stroke.

This module cannot submit a pump command, clear a marker, repeat a selection
or declare a line vented. Both the durable intent and the arrival receipt are
bound to one generation of manual-pump.pending, which is never edited here.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

import hardware
import manual034
import pump036
from desktop import rc_recover as rc
from modbus import NoResponse, write_request
from power_guard import PowerGuard
from run_record import encoded, write_new


def _english(zh, en):
    return en


def _manual(r, port):
    """Basic eligibility only. The worker always samples the hardware again."""
    if (type(r) is not rc.Reading or r.kind != "manual" or not r._evidence
            or r.port != port or r.alarm != 0 or r.motion != 0):
        return False
    ev = r._evidence
    c = ev.check
    if (ev.offline or c.standalone or c.run_id is not None or not c.valve
            or c.port != port or c.position != r.position or c.pump[4] or c.valve[4]
            or c.valve[2] != 8 and c.valve != manual034.TYPE_ONE
            or r.x1 is not (c.valve == manual034.TYPE_ONE)
            or ev.markers[0] is not None or ev.markers[2] is None):
        return False
    try:
        saved = rc._pending(ev.markers[1], None, _english)
        return bool(saved and not saved["standalone"]
                    and max(saved["start"], saved["target"]) <= c.capacity
                    and json.dumps(saved.get("identities")) == json.dumps([c.pump, c.valve])
                    and json.dumps(saved["binding"], sort_keys=True) == json.dumps(c.binding, sort_keys=True)
                    and (saved["port"] == port or r.original_port == saved["port"]))
    except (ValueError, TypeError, KeyError):
        return False


def _in_stroke(r, position, target):
    saved = rc._pending(r._evidence.markers[1], None, _english)
    lo, hi = sorted((saved["start"], saved["target"]))
    return (type(position) is type(target) is int and 0 < position <= hi
            and position >= lo and target in (saved["target"], position))


def eligible(reading):
    """Also check attempted(folder, reading) before enabling a new selection."""
    return (_manual(reading, 0) and not reading._evidence.route_token
            and _in_stroke(reading, reading.position, reading.target))


def _paths(folder, reading):
    _, raw, generation = reading._evidence.markers
    key = sha256(raw + encoded(generation)).hexdigest()
    prefix = f"manual-p8-{key}"
    return tuple(Path(folder) / f"{prefix}.{suffix}.json" for suffix in ("intent", "arrival"))


def attempted(folder, reading):
    if type(reading) is not rc.Reading or not reading._evidence or not reading._evidence.markers[1]:
        return False
    return any(p.exists() or p.is_symlink() for p in _paths(folder, reading))


def _intent(reading, position, target, speed):
    ev = reading._evidence
    return encoded(dict(event="valve_only_p8", schema=1,
                        pendingSHA256=sha256(ev.markers[1]).hexdigest(), generation=ev.markers[2],
                        pump=ev.check.pump, valve=ev.check.valve, capacity=ev.check.capacity,
                        source=0, destination=8, position=position, target=target, speed=speed,
                        stopped=True, pressureClear=True, wasteClear=True, x1=reading.x1))


def _receipt(intent, reviewed):
    return encoded(dict(event="valve_p8_verified", intentSHA256=sha256(intent).hexdigest(),
                        mode="read_only_review" if reviewed else "ack_and_readback",
                        port=8, valveTarget=8, samples=2, pumpUnchanged=True, pumpWrites=0))


def _read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
        raise ValueError("Invalid P8 record.")
    return path.read_bytes()


def _proof(folder, reading, *, same_pump, receipt, stationary=False):
    if not _manual(reading, 8):
        return False
    ev = reading._evidence
    try:
        folder = Path(folder)
        if rc._scope(folder, ev.runner, _english) or rc._markers(folder, _english) != ev.markers:
            return False
        intent, arrival = _paths(folder, reading)
        data = _read(intent)
        values = json.loads(data)
        pos, target, speed = values["position"], values["target"], values["speed"]
        if (type(speed) is not int or not 0 <= speed <= 65535 or not _in_stroke(reading, pos, target)
                or data != _intent(reading, pos, target, speed)
                or (same_pump and (pos, target, speed) != (reading.position, reading.target, ev.speed))):
            return False
        if stationary and (reading.position != pos or reading.target != pos or ev.speed != speed):
            return False
        if not receipt:
            return not (arrival.exists() or arrival.is_symlink())
        return _read(arrival) in (_receipt(data, False), _receipt(data, True))
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return False


def verified(folder, reading):
    """Same stopped pump readings and fresh P8, with an arrival receipt."""
    return _proof(folder, reading, same_pump=True, receipt=True)


def receipt_bound(folder, reading):
    """Same marker/devices at stable P8. Caller must check the new pump values."""
    return _proof(folder, reading, same_pump=False, receipt=True)


def stationary_bound(folder, reading):
    """P8 receipt and same positive position/speed, now with a matching target."""
    return _proof(folder, reading, same_pump=False, receipt=True, stationary=True)


def can_confirm(folder, reading):
    """An earlier attempted selection lacks its final arrival receipt."""
    return _proof(folder, reading, same_pump=True, receipt=False)


def _poll(pump, valve, expected, cancel, guard, tr):
    # An 8 s deadline also applies to each underlying read. Only a silent valve
    # during indexing can be polled again. Never tolerate a partial frame.
    pid, vid, _, pos, target, speed, motion = expected
    matches, delay = 0, manual034.FIRST_POLL
    while matches < 2:
        manual034._wait(cancel, tr, min(delay, guard()))
        if (manual034._identity(pump, True, tr) != pid
                or pump.read_registers(3, 2) != [pos, target]
                or pump.read_registers(7, 2) != [speed, motion]):
            raise ValueError(tr("切閥期間幫浦讀值改變，請立即核對。", "Pump changed during selection. Inspect immediately."))
        try:
            if manual034._identity(valve, False, tr) != vid:
                raise ValueError(tr("切換期間閥識別改變。", "Valve identity changed."))
            current, goal = valve.read_registers(1, 2)
        except NoResponse:
            matches, delay = 0, manual034.RECHECK_DELAY
            continue
        if not 0 <= current <= 8 or goal != 8:
            raise ValueError(tr("切閥回讀與 P8 目標不符。", "Unexpected valve position or target."))
        matches = matches + 1 if current == 8 else 0
        delay = manual034.POLL_INTERVAL
    guard()


def _run(config, wiring, folder, runner, cancel, lang, reading, *, review, confirmed,
         pressure_clear, waste_clear, allow_x1):
    report = pump036.Report(lang)
    tr = report.tr
    folder, config = Path(folder), deepcopy(config)
    def admissible(r):
        return can_confirm(folder, r) if review else (eligible(r) and not attempted(folder, r))
    if (wiring != "isolated" or config.get("valveModel") != hardware.VALVE_MODEL
            or confirmed is not True or pressure_clear is not True or waste_clear is not True
            or not admissible(reading) or reading._evidence.runner is not runner
            or allow_x1 is not reading.x1):
        raise ValueError(tr("須核對原接線、兩機停穩、無壓及 P8 廢液管路。不可重送。",
                            "Verify original wiring, physical stop, zero pressure and P8 waste line. No retry."))
    power = PowerGuard()
    changed = tr("設備或紀錄已變動，請重新核對。", "Devices or records changed. Recheck.")
    try:
        power.start()
        # RunRecord remains locked from fresh examination through receipt creation.
        with rc._checked_reading(config, wiring, folder, runner, cancel, lang) as fresh:
            if fresh != reading or not admissible(fresh):
                raise ValueError(changed)
            ev, c = fresh._evidence, fresh._evidence.check
            intent, arrival = _paths(folder, fresh)
            data = _intent(fresh, fresh.position, fresh.target, ev.speed)
            deadline = None

            def guard(write=False):
                manual034._wait(cancel, tr)
                power.check()
                if write:
                    if review or report.sent or _read(intent) != data or arrival.exists() or arrival.is_symlink():
                        raise ValueError(changed)
                    unchanged()
                if deadline is not None:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise manual034._expired(tr)
                    return remaining

            def unchanged():
                with runner.lock:
                    runner._require_inactive()
                    if runner.snapshot().get("recoveryRequired"):
                        raise ValueError(changed)
                if (rc._scope(folder, runner, tr) or pump036._bind(config, False) != c.binding
                        or rc._markers(folder, tr) != ev.markers):
                    raise ValueError(changed)
                power.check()
                manual034._wait(cancel, tr)

            unchanged()
            if not review:
                with pump036._Bus(config["pump"], report, guard) as pump, \
                        pump036._Bus(config["valve"], report, guard) as valve:
                    expected = (c.pump, c.valve, 0, fresh.position, fresh.target, ev.speed, 0)
                    if rc._sample(pump, valve, tr) != expected:
                        raise ValueError(changed)
                    manual034._wait(cancel, tr, .08)
                    if rc._sample(pump, valve, tr) != expected:
                        raise ValueError(changed)
                    unchanged()
                    # Exclusive, durable write before arming the sole valve frame.
                    write_new(intent, data)
                    valve.writes = [write_request(valve.address, 2, 8)]
                    valve.write_register(2, 8)
                    deadline = monotonic() + manual034.TIMEOUT
                    _poll(pump, valve, expected, cancel, guard, tr)
            unchanged()
            guard()
            if _read(intent) != data or arrival.exists() or arrival.is_symlink():
                raise ValueError(changed)
            proof = _receipt(data, review)
            write_new(arrival, proof)
            if _read(arrival) != proof:
                raise ValueError(changed)
            return tr("P8 已連續核對兩次，幫浦讀值未變。原行程仍鎖定。",
                      "P8 confirmed twice. Pump readings unchanged. Original stroke remains locked.")
    except Exception as exc:
        if report.sent:
            raise ValueError(tr("切閥指令可能已執行，不會重送。請核對實體閥位並重新讀取。 ",
                                "Selection may have occurred. No retry. Check the physical port and read again. ")
                             + str(exc)) from exc
        raise
    finally:
        power.close()


def select_waste(config, wiring, folder, runner, cancel, lang, reading, *, confirmed=False,
                 pressure_clear=False, waste_clear=False, allow_x1=False):
    return _run(config, wiring, folder, runner, cancel, lang, reading, review=False,
                confirmed=confirmed, pressure_clear=pressure_clear, waste_clear=waste_clear, allow_x1=allow_x1)


def confirm_arrival(config, wiring, folder, runner, cancel, lang, reading, *, confirmed=False,
                    pressure_clear=False, waste_clear=False, allow_x1=False):
    """Fresh read-only review after a lost echo or interrupted confirmation."""
    return _run(config, wiring, folder, runner, cancel, lang, reading, review=True,
                confirmed=confirmed, pressure_clear=pressure_clear, waste_clear=waste_clear, allow_x1=allow_x1)

